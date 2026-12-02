import asyncio
import io
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import UploadFile
from pypdf import PdfWriter
from sqlalchemy import func, select

from app.bot.services import customer
from app.bot.worker import deliver_one
from app.core.errors import DomainError
from app.db import models as m
from app.modules import files
from tests.conftest import checkout_data, create_order, login


async def test_promo_and_bonus_atomicity_cancellation(client, seed, factory):
    async with factory.begin() as db:
        user = await db.get(m.User, seed["customer"])
        user.bonus_balance = 3000
        db.add(m.BonusTransaction(user_id=user.id, amount=3000, reason="TEST_FIXTURE"))
        db.add(m.Promo(code="ONCE", kind="PERCENT", value=10, usage_limit=1, per_customer_limit=1, expires_at=m.now()+timedelta(days=1)))
    await login(client, "customer")
    body = checkout_data(seed)
    body.update(promo_code="ONCE", bonus_spend=3000, expected_total=29500)
    async def create(key):
        return await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": key})
    responses = await asyncio.gather(create("promo-checkout-01"), create("promo-checkout-02"))
    assert sorted(r.status_code for r in responses) == [200, 400]
    order = next(r.json() for r in responses if r.status_code == 200)
    assert order["discount"] == 2500 and order["bonus_spent"] == 3000
    async with factory() as db:
        assert (await db.get(m.User, seed["customer"])).bonus_balance == 0
        assert await db.scalar(select(func.count()).select_from(m.Redemption)) == 1
    cancelled = await client.post(f"/api/v1/orders/{order['id']}/cancel", json={"version": 1, "reason": "Changed mind"})
    assert cancelled.status_code == 200, cancelled.text
    assert (await client.get("/api/v1/auth/me")).json()["bonus_balance"] == 3000


async def test_refund_reverses_paid_completed_rewards_once(client, seed, factory):
    async with factory.begin() as db:
        db.add(m.Referral(referrer_id=seed["customer2"], customer_id=seed["customer"]))
    await login(client, "customer")
    order = await create_order(client, seed)
    await login(client, "operator")
    paid = await client.post(f"/api/v1/payments/{order['payment_id']}/confirm-cash", json={"version": 1, "amount": 35000}, headers={"Idempotency-Key": "refund-cash-key"})
    assert paid.status_code == 200, paid.text
    for action in ("accept", "start-preparation", "mark-ready", "complete"):
        response = await client.post(f"/api/v1/orders/{order['id']}/{action}", json={"version": order["version"]})
        assert response.status_code == 200, response.text
        order = response.json()
    await login(client, "admin")
    assert (await client.get("/api/v1/reports/summary")).json()["collected_revenue"] == 35000
    payload = {"version": paid.json()["version"], "amount": 35000, "reason": "Actual manual refund recorded"}
    first = await client.post(f"/api/v1/payments/{order['payment_id']}/refund", json=payload, headers={"Idempotency-Key": "refund-payment-key"})
    second = await client.post(f"/api/v1/payments/{order['payment_id']}/refund", json=payload, headers={"Idempotency-Key": "refund-payment-key"})
    assert first.status_code == second.status_code == 200, first.text
    report = (await client.get("/api/v1/reports/summary")).json()
    assert report["collected_revenue"] == 0 and report["refunded"] == 35000
    async with factory() as db:
        assert (await db.get(m.User, seed["customer"])).bonus_balance == 0
        assert (await db.get(m.User, seed["customer2"])).bonus_balance == 0


async def test_receipt_content_size_and_pdf_security():
    with pytest.raises(DomainError) as invalid:
        await files.validate(UploadFile(io.BytesIO(b"<script>evil</script>"), filename="receipt.png"))
    assert invalid.value.status == 415
    with pytest.raises(DomainError) as too_big:
        await files.validate(UploadFile(io.BytesIO(b"x"*(files.MAX_BYTES+1)), filename="receipt.png"))
    assert too_big.value.status == 413
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    data = io.BytesIO()
    writer.write(data)
    valid = await files.validate(UploadFile(io.BytesIO(data.getvalue()), filename="receipt.pdf"))
    assert valid[1] == "application/pdf"
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject
    writer._root_object[NameObject("/OpenAction")] = DictionaryObject({NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert('unsafe')")})
    data = io.BytesIO()
    writer.write(data)
    with pytest.raises(DomainError):
        await files.validate(UploadFile(io.BytesIO(data.getvalue()), filename="receipt.pdf"))
    with pytest.raises(DomainError):
        files.resolve("../../.env")


async def test_notifications_retry_without_order_corruption(seed, factory):
    async with factory.begin() as db:
        user = await db.get(m.User, seed["customer"])
        user.telegram_id = 123456
        job = m.Notification(user_id=user.id, text="Test outbox")
        db.add(job)
        await db.flush()
        identity = job.id
    fake_bot = AsyncMock()
    fake_bot.send_message.side_effect = RuntimeError("network unavailable")
    assert await deliver_one(fake_bot, factory)
    async with factory.begin() as db:
        job = await db.get(m.Notification, identity)
        assert job.sent_at is None and job.attempts == 1 and job.last_error == "TRANSIENT_TELEGRAM_ERROR"
        job.next_attempt = m.now()-timedelta(seconds=1)
    fake_bot.send_message.side_effect = None
    assert await deliver_one(fake_bot, factory)
    async with factory() as db:
        assert (await db.get(m.Notification, identity)).sent_at is not None


async def test_telegram_registration_referral_self_and_duplicate_prevention(seed, factory):
    async with factory.begin() as db:
        user = await customer(db, 456789, "Telegram test", seed["customer"])
        identity = user.id
    async with factory.begin() as db:
        again = await customer(db, 456789, "Different name", seed["customer2"])
        assert again.id == identity
    async with factory() as db:
        referral = await db.scalar(select(m.Referral).where(m.Referral.customer_id == identity))
        assert referral.referrer_id == seed["customer"]
        assert await db.scalar(select(func.count()).select_from(m.Referral)) == 1


async def test_cart_saved_options_and_favorites(client, seed):
    await login(client, "customer")
    data = checkout_data(seed)["items"][0]
    added = await client.post("/api/v1/cart/items", json=data)
    assert added.status_code == 200, added.text
    item = added.json()["items"][0]
    updated = await client.patch(f"/api/v1/cart/items/{item['id']}", json={**data, "quantity": 3, "version": item["version"]})
    assert updated.status_code == 200 and updated.json()["items"][0]["quantity"] == 3
    assert (await client.put(f"/api/v1/favorites/{seed['product']}")).status_code == 200
    assert len((await client.get("/api/v1/favorites")).json()) == 1
    assert (await client.request("DELETE", f"/api/v1/cart/items/{item['id']}", json={"version": updated.json()["items"][0]["version"]})).status_code == 200


async def test_parallel_bonus_spend_cannot_reuse_stale_balance(client, seed, factory):
    async with factory.begin() as db:
        user = await db.get(m.User, seed["customer"])
        user.bonus_balance = 2000
        db.add(m.BonusTransaction(user_id=user.id, amount=2000, reason="TEST_FIXTURE"))
    await login(client, "customer")
    body = checkout_data(seed)
    body.update(bonus_spend=2000, expected_total=33000)
    async def checkout(key):
        return await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": key})
    replies = await asyncio.gather(checkout("bonus-concurrency-01"), checkout("bonus-concurrency-02"))
    assert sorted(r.status_code for r in replies) == [200, 400]
    async with factory() as db:
        assert await db.scalar(select(func.sum(m.BonusTransaction.amount)).where(m.BonusTransaction.user_id == seed["customer"])) == 0
        assert (await db.get(m.User, seed["customer"])).bonus_balance == 0


async def test_database_rejects_snapshot_and_history_changes(client, seed, factory):
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError
    await login(client, "customer")
    order = await create_order(client, seed)
    async with factory() as db:
        with pytest.raises(IntegrityError):
            await db.execute(update(m.OrderItem).where(m.OrderItem.order_id == order["id"]).values(unit_price=1))
        await db.rollback()
        with pytest.raises(IntegrityError):
            await db.execute(update(m.Order).where(m.Order.id == order["id"]).values(total=1, subtotal=1))
        await db.rollback()


async def test_product_revenue_cannot_be_negative_when_bonus_covers_delivery(client, seed, factory):
    async with factory.begin() as db:
        user = await db.get(m.User, seed["customer"])
        user.bonus_balance = 34000
        db.add(m.BonusTransaction(user_id=user.id, amount=34000, reason="TEST_FIXTURE"))
    await login(client, "customer")
    body = checkout_data(seed, fulfillment="DELIVERY")
    body.update(bonus_spend=34000, expected_total=1000)
    order = (await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": "bonus-delivery-revenue"})).json()
    assert order["total"] == 1000
    await login(client, "admin")
    paid = await client.post(f"/api/v1/payments/{order['payment_id']}/confirm-cash", json={"version": 1, "amount": 1000}, headers={"Idempotency-Key": "bonus-delivery-payment"})
    assert paid.status_code == 200
    products = (await client.get("/api/v1/reports/products")).json()
    assert products[0]["revenue"] == 0
    assert (await client.get("/api/v1/reports/summary")).json()["collected_revenue"] == 1000
