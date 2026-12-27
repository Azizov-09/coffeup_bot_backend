import asyncio
import io
from unittest.mock import AsyncMock

from aiogram import Bot
from PIL import Image
from sqlalchemy import func, select, update

from app.bot.worker import deliver_one
from app.core.errors import DomainError
from app.db import models as m
from app.modules import orders
from app.modules import schemas as s
from tests.conftest import checkout_data, create_order, login


async def test_cash_delivery_lifecycle_and_branch_privacy(client, seed):
    await login(client, "customer")
    order = await create_order(client, seed, fulfillment="DELIVERY")
    assert order["total"] == 35000
    oid = order["id"]
    await login(client, "outsider")
    assert (await client.get(f"/api/v1/orders/{oid}")).status_code == 403
    assert (await client.get("/api/v1/orders")).json()["total"] == 0
    await login(client, "operator")
    order = (await client.post(f"/api/v1/orders/{oid}/accept", json={"version": order["version"]})).json()
    await login(client, "barista")
    view = (await client.get(f"/api/v1/orders/{oid}")).json()
    assert view["address_snapshot"] is None and view["customer_id"] is None and view["total"] is None
    assert view["items"][0]["unit_price"] is None
    assert (await client.get("/api/v1/reports/summary")).status_code == 403
    assert (await client.get(f"/api/v1/payments/{order['payment_id']}")).status_code == 403
    for action in ("start-preparation", "mark-ready"):
        response = await client.post(f"/api/v1/orders/{oid}/{action}", json={"version": order["version"]})
        assert response.status_code == 200, response.text
        order = response.json()
    await login(client, "operator")
    assert (await client.post(f"/api/v1/orders/{oid}/complete", json={"version": order["version"]})).status_code == 409
    pid = (await client.get(f"/api/v1/orders/{oid}")).json()["payment_id"]
    payment = (await client.get(f"/api/v1/payments/{pid}")).json()
    paid = await client.post(f"/api/v1/payments/{pid}/confirm-cash", json={"version": payment["version"], "amount": payment["amount"]}, headers={"Idempotency-Key": "cash-approval-01"})
    assert paid.status_code == 200, paid.text
    assert (await client.post(f"/api/v1/orders/{oid}/complete", json={"version": order["version"]})).status_code == 409
    for action in ("dispatch", "complete"):
        order = (await client.post(f"/api/v1/orders/{oid}/{action}", json={"version": order["version"]})).json()
    assert order["status"] == "COMPLETED"
    await login(client, "customer")
    assert (await client.get("/api/v1/auth/me")).json()["bonus_balance"] == 1050


async def test_hot_dog_bread_choices_keep_selected_size_price(client, seed, factory):
    async with factory.begin() as db:
        product = await db.get(m.Product, seed["product"])
        product.name = "Hot Dog"
        product.flavors = ["Klassik"]

    await login(client, "customer")
    quoted_items = []
    for bread in ("Non", "Baton"):
        body = checkout_data(seed)
        body["items"][0]["flavor"] = bread
        response = await client.post("/api/v1/orders/quote", json=body)
        assert response.status_code == 200, response.text
        item = response.json()["items"][0]
        assert item["flavor"] == bread
        quoted_items.append(item)

    assert quoted_items[0]["size"] == quoted_items[1]["size"] == "M"
    assert quoted_items[0]["unit_price"] == quoted_items[1]["unit_price"] == 25000


async def test_new_order_outbox_targets_staff_and_includes_persisted_payment(client, seed, factory):
    async with factory.begin() as db:
        card = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER"))
        qr = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "QR_TRANSFER"))
        card.active, card.recipient, card.card_number = (
            True,
            "Synthetic payment recipient",
            "8600000000000000",
        )
        qr.active, qr.qr_path = True, "qr-test.png"

    await login(client, "customer")
    for method in ("CASH", "CARD_TRANSFER", "QR_TRANSFER"):
        order = await create_order(client, seed, method, key=f"notify-{method.lower()}")
        async with factory() as db:
            notifications = (
                await db.scalars(
                    select(m.Notification).where(
                        m.Notification.order_id == order["id"],
                        m.Notification.event == "NEW",
                    )
                )
            ).all()
            recipients = [
                await db.get(m.User, notification.user_id)
                for notification in notifications
            ]
            assert recipients
            assert all(user.role in {"ADMIN", "OPERATOR", "BARISTA"} for user in recipients)
            assert {user.role for user in recipients} >= {"ADMIN", "OPERATOR", "BARISTA"}
            assert all(method in notification.text for notification in notifications)
            assert all("UNPAID" in notification.text for notification in notifications)
            assert len({notification.event_key for notification in notifications}) == len(notifications)


async def test_customer_receipt_and_payment_status_notifications(client, seed, factory):
    async with factory.begin() as db:
        card = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER"))
        card.active, card.recipient, card.card_number = (
            True,
            "Synthetic payment recipient",
            "8600000000000000",
        )
        customer = await db.get(m.User, seed["customer"])
        customer.telegram_id = 789001

    await login(client, "customer")
    order = await create_order(client, seed, "CARD_TRANSFER", key="customer-payment-notice")

    def receipt_bytes(color: str) -> bytes:
        image = io.BytesIO()
        Image.new("RGB", (30, 30), color).save(image, "PNG")
        return image.getvalue()

    async def upload_receipt(color: str):
        return await client.post(
            f"/api/v1/payments/{order['payment_id']}/receipts",
            files={"file": ("receipt.png", receipt_bytes(color), "image/png")},
        )

    async def deliver_to_customer(bot):
        async with factory.begin() as db:
            await db.execute(
                update(m.Notification)
                .where(
                    m.Notification.order_id == order["id"],
                    m.Notification.user_id != seed["customer"],
                )
                .values(sent_at=m.now())
            )
        assert await deliver_one(bot, factory)

    first_receipt = await upload_receipt("white")
    assert first_receipt.status_code == 200
    bot = AsyncMock(spec=Bot)
    await deliver_to_customer(bot)
    assert "Chekingiz qabul qilindi" in bot.send_message.call_args.args[1]
    assert "Yangi buyurtma" not in bot.send_message.call_args.args[1]

    await login(client, "operator")
    payment = (await client.get(f"/api/v1/payments/{order['payment_id']}")).json()
    unauthorized = await client.post(
        f"/api/v1/payments/{order['payment_id']}/reject",
        json={
            "version": payment["version"],
            "amount": payment["amount"],
            "reason": "Synthetic manual review rejection",
        },
        headers={"Idempotency-Key": "customer-payment-reject"},
    )
    assert unauthorized.status_code == 403
    await login(client, "admin")
    rejected = await client.post(
        f"/api/v1/payments/{order['payment_id']}/reject",
        json={
            "version": payment["version"],
            "amount": payment["amount"],
            "reason": "Synthetic manual review rejection",
        },
        headers={"Idempotency-Key": "customer-payment-reject"},
    )
    assert rejected.status_code == 200, rejected.text
    await deliver_to_customer(bot)
    rejected_call = bot.send_message.call_args
    assert "TO‘LOVINGIZ TASDIQLANMADI" in rejected_call.args[1]
    retry_button = rejected_call.kwargs["reply_markup"].inline_keyboard[0][0]
    assert retry_button.callback_data == "receipt:" + order["payment_id"]

    await login(client, "customer")
    second_receipt = await upload_receipt("gray")
    assert second_receipt.status_code == 200
    await deliver_to_customer(bot)
    assert "Chekingiz qabul qilindi" in bot.send_message.call_args.args[1]

    await login(client, "admin")
    payment = (await client.get(f"/api/v1/payments/{order['payment_id']}")).json()
    approved = await client.post(
        f"/api/v1/payments/{order['payment_id']}/approve",
        json={"version": payment["version"], "amount": payment["amount"]},
        headers={"Idempotency-Key": "customer-payment-approve"},
    )
    assert approved.status_code == 200, approved.text
    await deliver_to_customer(bot)
    assert "TO‘LOVINGIZ TASDIQLANDI!" in bot.send_message.call_args.args[1]


async def test_delivery_zone_boundary_outside_and_invalid_config(seed, factory):
    async with factory() as db:
        branch = await db.get(m.Branch, seed["branch"])
        inside = s.AddressIn(latitude=branch.latitude, longitude=branch.longitude)
        assert orders.validate_delivery_location(branch, inside) == 0

        outside = s.AddressIn(latitude=42.0, longitude=69.28)
        try:
            orders.validate_delivery_location(branch, outside)
        except DomainError as exc:
            assert exc.code == "OUTSIDE_DELIVERY_AREA"
        else:
            raise AssertionError("Outside GPS location was accepted")

        branch.delivery_radius_km = 0
        try:
            orders.validate_delivery_location(branch, inside)
        except DomainError as exc:
            assert exc.code == "DELIVERY_CONFIG_INVALID"
        else:
            raise AssertionError("Invalid delivery configuration was accepted")


async def test_duplicate_checkout_is_atomic(client, seed, factory):
    await login(client, "customer")
    body = checkout_data(seed)
    body["expected_total"] = 35000
    async def checkout():
        return await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": "same-checkout-key"})
    first, second = await asyncio.gather(checkout(), checkout())
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    body["notes"] = "different"
    assert (await checkout()).status_code == 409
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.Order)) == 1


async def test_price_tampering_and_location_validation(client, seed):
    await login(client, "customer")
    body = checkout_data(seed)
    body["expected_total"] = 1
    assert (await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": "tamper-test-key"})).status_code == 409
    body["items"][0]["price"] = 1
    assert (await client.post("/api/v1/orders/quote", json=body)).status_code == 422
    for location in ({"latitude": 91, "longitude": 69}, {"latitude": 41}, {"address": ""}):
        body = checkout_data(seed, fulfillment="DELIVERY")
        body["address"] = location
        assert (await client.post("/api/v1/orders/quote", json=body)).status_code == 422


async def test_transfer_receipt_reject_resubmit_concurrent_approval(client, seed, factory):
    async with factory.begin() as db:
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER"))
        setting.active = True
        setting.recipient = "Test fixture recipient"
        setting.card_number = "8600000000000000"
    await login(client, "customer")
    order = await create_order(client, seed, "CARD_TRANSFER")
    oid, pid = order["id"], order["payment_id"]
    await login(client, "operator")
    order = (await client.post(f"/api/v1/orders/{oid}/accept", json={"version": 1})).json()
    assert (await client.post(f"/api/v1/orders/{oid}/start-preparation", json={"version": order["version"]})).status_code == 409
    await login(client, "customer")
    def receipt(color):
        buf = io.BytesIO()
        Image.new("RGB", (30, 30), color).save(buf, "PNG")
        return buf.getvalue()
    image = receipt("white")
    response = await client.post(f"/api/v1/payments/{pid}/receipts", files={"file": ("../../unsafe.exe", image, "application/octet-stream")})
    assert response.status_code == 200, response.text
    rid = response.json()["id"]
    await login(client, "barista")
    assert (await client.get(f"/api/v1/receipts/{rid}/file")).status_code == 403
    await login(client, "customer2")
    assert (await client.get(f"/api/v1/receipts/{rid}/file")).status_code == 403
    await login(client, "operator")
    payment = (await client.get(f"/api/v1/payments/{pid}")).json()
    unauthorized = await client.post(f"/api/v1/payments/{pid}/reject", json={"version": payment["version"], "amount": 35000, "reason": "Funds not received"}, headers={"Idempotency-Key": "reject-payment-01"})
    assert unauthorized.status_code == 403
    await login(client, "admin")
    payment = (await client.get(f"/api/v1/payments/{pid}")).json()
    rejected = await client.post(f"/api/v1/payments/{pid}/reject", json={"version": payment["version"], "amount": 35000, "reason": "Funds not received"}, headers={"Idempotency-Key": "reject-payment-01"})
    assert rejected.status_code == 200, rejected.text
    await login(client, "customer")
    assert (await client.post(f"/api/v1/payments/{pid}/receipts", files={"file": ("receipt.png", image, "image/png")})).status_code == 409
    uploaded = await client.post(f"/api/v1/payments/{pid}/receipts", files={"file": ("receipt.png", receipt("gray"), "image/png")})
    assert uploaded.status_code == 200, uploaded.text
    await login(client, "admin")
    payment = (await client.get(f"/api/v1/payments/{pid}")).json()
    data = {"version": payment["version"], "amount": 35000}
    async def approve():
        return await client.post(f"/api/v1/payments/{pid}/approve", json=data, headers={"Idempotency-Key": "approve-payment-01"})
    one, two = await asyncio.gather(approve(), approve())
    assert one.status_code == two.status_code == 200
    assert one.json() == two.json()
    assert (await client.post(f"/api/v1/orders/{oid}/start-preparation", json={"version": order["version"]})).status_code == 200
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.Audit).where(m.Audit.action == "PAYMENT_PAID")) == 1
