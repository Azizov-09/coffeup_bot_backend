"""Transactional pricing, checkout and lifecycle used by HTTP and Telegram."""
import hashlib
import json
import math
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.core.security import branch_access
from app.db import models as m
from app.modules import schemas as s
from app.modules.common import audit, get, version

TRANSITIONS = {
    "NEW": {"ACCEPTED", "CANCELLED"}, "ACCEPTED": {"PREPARING", "CANCELLED"},
    "PREPARING": {"READY", "CANCELLED"}, "READY": {"DELIVERING", "COMPLETED", "CANCELLED"},
    "DELIVERING": {"COMPLETED", "CANCELLED"}, "COMPLETED": set(), "CANCELLED": set(),
}
ACTIONS = {"accept": "ACCEPTED", "start-preparation": "PREPARING", "mark-ready": "READY", "dispatch": "DELIVERING", "complete": "COMPLETED", "cancel": "CANCELLED"}


async def finance_lock(db: AsyncSession) -> None:
    # One transaction lock provides an explicit safe baseline for a single-shop monolith.
    # All order/payment/promo/bonus writers acquire this before locking any entity.
    await db.execute(text("SELECT pg_advisory_xact_lock(76001901)"))


def distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    h = math.sin((b-a)/2)**2 + math.cos(a)*math.cos(b)*math.sin(math.radians(lon2-lon1)/2)**2
    return 6371.0088 * 2 * math.asin(min(1, math.sqrt(h)))


def validate_delivery_location(branch: m.Branch, address: s.AddressIn) -> float | None:
    values = (branch.latitude, branch.longitude, branch.delivery_radius_km)
    require(
        all(math.isfinite(float(value)) for value in values)
        and -90 <= branch.latitude <= 90
        and -180 <= branch.longitude <= 180
        and branch.delivery_radius_km > 0,
        "DELIVERY_CONFIG_INVALID",
        "Yetkazib berish sozlamasi noto‘g‘ri. Iltimos, operator bilan bog‘laning",
        409,
    )
    if address.latitude is None or address.longitude is None:
        return None
    require(
        math.isfinite(address.latitude)
        and math.isfinite(address.longitude)
        and -90 <= address.latitude <= 90
        and -180 <= address.longitude <= 180,
        "INVALID_LOCATION",
        "Lokatsiya koordinatalari noto‘g‘ri",
        422,
    )
    km = distance(branch.latitude, branch.longitude, address.latitude, address.longitude)
    require(
        km <= branch.delivery_radius_km,
        "OUTSIDE_DELIVERY_AREA",
        "Yetkazib berish hududidan tashqarida",
    )
    return km


def branch_open(branch: m.Branch, at: datetime | None = None) -> bool:
    current = (at or m.now()).astimezone(ZoneInfo("Asia/Tashkent")).strftime("%H:%M")
    if branch.opens_at == branch.closes_at:
        return True
    if branch.opens_at < branch.closes_at:
        return branch.opens_at <= current < branch.closes_at
    return current >= branch.opens_at or current < branch.closes_at


def visible_orders(actor: m.User):
    stmt = select(m.Order)
    if actor.role == "CUSTOMER":
        return stmt.where(m.Order.customer_id == actor.id)
    if actor.role != "ADMIN":
        return stmt.where(m.Order.branch_id.in_(select(m.Assignment.branch_id).where(m.Assignment.user_id == actor.id)))
    return stmt


async def access(db: AsyncSession, actor: m.User, order: m.Order) -> None:
    if actor.role == "CUSTOMER":
        require(order.customer_id == actor.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
    else:
        await branch_access(db, actor, order.branch_id)


async def customer_for(db: AsyncSession, actor: m.User, data: s.Checkout) -> m.User:
    customer_id = data.customer_id or actor.id
    if actor.role == "CUSTOMER":
        require(customer_id == actor.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
    else:
        await branch_access(db, actor, data.branch_id)
        require(data.customer_id is not None, "CUSTOMER_REQUIRED", "Mijozni tanlang")
    customer = await get(db, m.User, customer_id, True)
    require(customer.active and customer.role == "CUSTOMER", "INVALID_CUSTOMER", "Mijoz faol emas")
    return customer


async def price(db: AsyncSession, customer: m.User, data: s.Checkout) -> s.Quote:
    branch = await get(db, m.Branch, data.branch_id)
    require(branch.active and branch_open(branch), "BRANCH_CLOSED", "Filial yopiq")
    lines = []
    subtotal = 0
    for item in data.items:
        product = await get(db, m.Product, item.product_id)
        category = await get(db, m.Category, product.category_id)
        available = await db.get(m.ProductAvailability, (item.product_id, branch.id))
        require(product.active and category.active and (available is None or available.available), "PRODUCT_UNAVAILABLE", "Mahsulot mavjud emas")
        flavor = product.flavors[0] if len(product.flavors) == 1 else item.flavor
        temperature = product.temperatures[0] if len(product.temperatures) == 1 else item.temperature
        sugar = product.sugar_levels[0] if len(product.sugar_levels) == 1 else item.sugar
        require(flavor in product.flavors, "INVALID_FLAVOR", "Ta’m mavjud emas")
        require(temperature in product.temperatures and sugar in product.sugar_levels, "INVALID_COMBINATION", "Mahsulot tanlovlari noto‘g‘ri")
        variants = (
            await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id))
        ).all()
        require(bool(variants), "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
        variant = next((variant for variant in variants if variant.size == item.size), None)
        if variant is None and len(variants) == 1:
            variant = variants[0]
        require(variant is not None, "INVALID_SIZE", "Hajm mavjud emas")
        assert variant is not None
        require(variant.price > 0, "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
        options = []
        unit_price = variant.price
        for option_id in item.option_ids:
            option = await get(db, m.ProductOption, option_id)
            require(option.active and (not option.product_ids or product.id in option.product_ids), "INVALID_OPTION", "Qo‘shimcha mavjud emas")
            unit_price += option.price
            options.append({"id": option.id, "name": option.name, "kind": option.kind, "price": option.price})
        snapshot = {"flavor": flavor, "name": product.name, "size": variant.size, "temperature": temperature, "sugar": sugar, "options": options}
        lines.append(s.PricedItem(product_id=product.id, quantity=item.quantity, unit_price=unit_price, **snapshot))
        subtotal += unit_price * item.quantity
    require(subtotal >= branch.minimum_order, "MINIMUM_ORDER", "Minimal buyurtma summasiga yetmadi")
    km = None
    delivery_fee = 0
    if data.fulfillment == "DELIVERY":
        require(data.address is not None, "ADDRESS_REQUIRED", "Manzil kiriting")
        assert data.address is not None
        if data.address.latitude is not None and data.address.longitude is not None:
            km = validate_delivery_location(branch, data.address)
        delivery_fee = 0  # Customer delivery and taxi fees are always free.
    discount = 0
    if data.promo_code:
        promo = await db.scalar(select(m.Promo).where(m.Promo.code == data.promo_code.upper()))
        require(promo is not None, "PROMO_INVALID", "Promokod topilmadi")
        assert promo is not None
        uses = await db.scalar(select(func.count()).select_from(m.Redemption).where(m.Redemption.customer_id == customer.id, m.Redemption.promo_id == promo.id))
        require(promo.active and promo.expires_at > m.now() and promo.uses < promo.usage_limit and (uses or 0) < promo.per_customer_limit and subtotal >= promo.minimum_order, "PROMO_INVALID", "Promokod shartlari bajarilmadi")
        discount = min(subtotal, promo.value if promo.kind == "FIXED" else subtotal * promo.value // 100)
    require(data.bonus_spend <= customer.bonus_balance, "BONUS_INSUFFICIENT", "Bonus yetarli emas")
    order_surcharge = 10000
    total = subtotal + order_surcharge + delivery_fee - discount - data.bonus_spend
    require(total > 0, "INVALID_TOTAL", "To‘lov summasi musbat bo‘lishi kerak")
    return s.Quote(order_surcharge=order_surcharge, items=lines, subtotal=subtotal, delivery_fee=delivery_fee, discount=discount, bonus_spent=data.bonus_spend, total=total, straight_line_km=round(km, 2) if km is not None else None)


def notification_event(message: str) -> str:
    if message == "Chek tekshiruvga yuborildi":
        return "RECEIPT"
    if message.startswith("To‘lov: "):
        return "PAYMENT_" + message.split(": ", 1)[1]
    return message


async def notify(db: AsyncSession, order: m.Order, message: str, *, receipt_id: str | None = None) -> None:
    if db.info.get("suppress_notifications"):
        return
    event = notification_event(message)
    targets = set() if event == "NEW" else {order.customer_id}
    targets.update((await db.scalars(select(m.User.id).where(m.User.active.is_(True), ((m.User.role == "ADMIN") | (m.User.role.in_(["OPERATOR", "BARISTA"]) & m.User.id.in_(select(m.Assignment.user_id).where(m.Assignment.branch_id == order.branch_id))))))).all())
    payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
    occurrence = receipt_id or str(payment.version if event.startswith("PAYMENT_") and payment else order.version)
    recipients = (await db.scalars(select(m.User).where(m.User.id.in_(targets)))).all()
    notification_text = f"Buyurtma {order.number}: {message}"
    if event == "NEW":
        customer = await get(db, m.User, order.customer_id)
        items = (
            await db.scalars(
                select(m.OrderItem)
                .where(m.OrderItem.order_id == order.id)
                .order_by(m.OrderItem.id)
            )
        ).all()
        item_lines = [
            f"- {item.snapshot.get('name', 'Mahsulot')} ({item.snapshot.get('size', '')}) "
            f"x{item.quantity} = {item.unit_price * item.quantity if item.unit_price is not None else 0} UZS"
            for item in items
        ]
        address = order.address_snapshot or {}
        gps = (
            f"{address.get('latitude')},{address.get('longitude')}"
            if address.get("latitude") is not None and address.get("longitude") is not None
            else "Mavjud emas"
        )
        written_address = address.get("address") or "Mavjud emas"
        notification_text = (
            f"Yangi buyurtma #{order.number}\n"
            f"Mijoz: {customer.name}\nTelefon: {customer.phone or 'Mavjud emas'}\n"
            + "\n".join(item_lines)
            + f"\nMahsulotlar jami: {order.subtotal} UZS"
            f"\nUstama: {order.order_surcharge} UZS"
            f"\nYetkazib berish: {order.delivery_fee} UZS"
            f"\nChegirma: {order.discount} UZS"
            f"\nBonus: {order.bonus_spent} UZS"
            f"\nYakuniy to‘lov: {order.total} UZS"
            f"\nTo‘lov usuli: {payment.method if payment else 'Mavjud emas'}"
            f"\nTo‘lov holati: {payment.status if payment else 'Mavjud emas'}"
            f"\nBuyurtma turi: {order.fulfillment}"
            f"\nGPS: {gps}"
            f"\nManzil: {written_address}"
            f"\nVaqt: {order.created_at.isoformat()}"
        )
    for target in recipients:
        await db.execute(insert(m.Notification).values(user_id=target.id, required_role=target.role, order_id=order.id, receipt_id=receipt_id, event=event, event_key=f"{order.id}:{event}:{occurrence}:{target.id}", text=notification_text).on_conflict_do_nothing(index_elements=["event_key"]))


async def checkout(db: AsyncSession, actor: m.User, data: s.Checkout, key: str) -> m.Order:
    await finance_lock(db)
    customer = await customer_for(db, actor, data)
    hashed = hashlib.sha256(json.dumps(data.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    previous = await db.scalar(select(m.Order).where(m.Order.customer_id == customer.id, m.Order.idempotency_key == key))
    if previous:
        require(previous.request_hash == hashed, "IDEMPOTENCY_CONFLICT", "Kalit boshqa buyurtma uchun ishlatilgan", 409)
        return previous
    quoted = await price(db, customer, data)
    require(data.expected_total is not None and quoted.total == data.expected_total, "PRICE_CHANGED", "Joriy narxni tasdiqlang", 409)
    destination: dict[str, Any] = {}
    if data.payment_method != "CASH":
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == data.payment_method, m.PaymentSetting.active.is_(True)))
        require(setting is not None, "PAYMENT_UNAVAILABLE", "To‘lov usuli sozlanmagan", 409)
        assert setting is not None
        require(
            bool(setting.card_number and setting.recipient.strip())
            if data.payment_method == "CARD_TRANSFER"
            else bool(setting.qr_path),
            "PAYMENT_UNAVAILABLE",
            "To‘lov rekvizitlari mavjud emas",
            409,
        )
        destination = {"recipient": setting.recipient, "card_number": setting.card_number, "qr_path": setting.qr_path}
    order = m.Order(number="CU-" + m.uid().replace("-", "")[:20].upper(), customer_id=customer.id, branch_id=data.branch_id, fulfillment=data.fulfillment, address_snapshot=data.address.model_dump() if data.address and data.fulfillment == "DELIVERY" else None, subtotal=quoted.subtotal, order_surcharge=quoted.order_surcharge, delivery_fee=quoted.delivery_fee, discount=quoted.discount, bonus_spent=quoted.bonus_spent, total=quoted.total, notes=data.notes, idempotency_key=key, request_hash=hashed)
    db.add(order)
    await db.flush()
    for line in quoted.items:
        db.add(m.OrderItem(order_id=order.id, product_id=line.product_id, snapshot=line.model_dump(exclude={"product_id", "quantity", "unit_price"}), quantity=line.quantity, unit_price=line.unit_price))
    db.add(m.Payment(order_id=order.id, method=data.payment_method, amount=quoted.total, destination_snapshot=destination))
    db.add(m.OrderHistory(order_id=order.id, actor_id=actor.id, status="NEW"))
    if data.promo_code:
        promo = await db.scalar(select(m.Promo).where(m.Promo.code == data.promo_code.upper()))
        assert promo is not None
        promo.uses += 1
        db.add(m.Redemption(promo_id=promo.id, customer_id=customer.id, order_id=order.id))
    if quoted.bonus_spent:
        customer.bonus_balance -= quoted.bonus_spent
        customer.version += 1
        db.add(m.BonusTransaction(user_id=customer.id, order_id=order.id, amount=-quoted.bonus_spent, reason="SPEND"))
    cart = await db.scalar(select(m.Cart).where(m.Cart.user_id == customer.id))
    if cart:
        from sqlalchemy import delete
        await db.execute(delete(m.CartItem).where(m.CartItem.cart_id == cart.id))
        cart.version += 1
    audit(db, actor, "ORDER_CREATED", order)
    await db.flush()
    await notify(db, order, "NEW")
    await db.flush()
    return order


async def restore_spend(db: AsyncSession, order: m.Order) -> None:
    if not order.bonus_spent:
        return
    existing = await db.scalar(select(m.BonusTransaction).where(m.BonusTransaction.order_id == order.id, m.BonusTransaction.reason == "RESTORE"))
    if not existing:
        customer = await get(db, m.User, order.customer_id, True)
        customer.bonus_balance += order.bonus_spent
        customer.version += 1
        db.add(m.BonusTransaction(user_id=customer.id, order_id=order.id, amount=order.bonus_spent, reason="RESTORE"))


async def reward(db: AsyncSession, order: m.Order) -> None:
    config = await db.get(m.SystemSetting, "global")
    percent = config.bonus_percent if config else 3
    customer = await get(db, m.User, order.customer_id, True)
    amount = order.total * percent // 100
    if amount:
        customer.bonus_balance += amount
        customer.version += 1
        db.add(m.BonusTransaction(user_id=customer.id, order_id=order.id, amount=amount, reason="EARN"))
    referral = await db.scalar(select(m.Referral).where(m.Referral.customer_id == customer.id).with_for_update())
    if referral and not referral.rewarded:
        referrer = await get(db, m.User, referral.referrer_id, True)
        reward_amount = config.referral_reward if config else 5000
        if reward_amount:
            referrer.bonus_balance += reward_amount
            referrer.version += 1
            db.add(m.BonusTransaction(user_id=referrer.id, order_id=order.id, amount=reward_amount, reason="REFERRAL"))
        referral.rewarded = True


async def transition(db: AsyncSession, actor: m.User, identity: str, action: str, data: s.Action) -> m.Order:
    await finance_lock(db)
    order = await get(db, m.Order, identity, True)
    await access(db, actor, order)
    target = ACTIONS[action]
    if actor.role == "CUSTOMER":
        require(target == "CANCELLED" and order.status == "NEW", "FORBIDDEN", "Bekor qilishga ruxsat yo‘q", 403)
    if actor.role == "WAITER":
        require(target in {"ACCEPTED", "DELIVERING", "COMPLETED", "CANCELLED"}, "FORBIDDEN", "Ofitsiantga bu amalga ruxsat yo‘q", 403)
    require(target in TRANSITIONS[order.status], "INVALID_TRANSITION", "Buyurtma holatini o‘zgartirib bo‘lmaydi", 409)
    payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
    assert payment is not None
    if target == "PREPARING":
        require(payment.method == "CASH" or payment.status == "PAID", "PAYMENT_REQUIRED", "Avval to‘lovni tasdiqlang", 409)
    if target == "DELIVERING":
        require(order.fulfillment == "DELIVERY", "INVALID_TRANSITION", "Olib ketish buyurtmasi", 409)
    if target == "COMPLETED":
        require(payment.status == "PAID", "PAYMENT_REQUIRED", "To‘lov tasdiqlanmagan", 409)
        require(order.status == ("READY" if order.fulfillment == "PICKUP" else "DELIVERING"), "INVALID_TRANSITION", "Yetkazib berish hali boshlanmagan", 409)
    if target == "CANCELLED":
        require(bool(data.reason.strip()), "REASON_REQUIRED", "Sabab kiriting")
        require(payment.status != "PAID", "REFUND_REQUIRED", "Avval qaytarilgan mablag‘ni qayd eting", 409)
        await restore_spend(db, order)
    version(order, data.version)
    order.status = target
    db.add(m.OrderHistory(order_id=order.id, actor_id=actor.id, status=target, reason=data.reason))
    if target == "COMPLETED":
        await reward(db, order)
    audit(db, actor, "ORDER_" + target, order, reason=data.reason)
    await notify(db, order, target)
    await db.flush()
    return order


async def serialize(db: AsyncSession, actor: m.User, order: m.Order) -> dict[str, Any]:
    result = {c.name: getattr(order, c.name) for c in m.Order.__table__.columns if c.name not in {"idempotency_key", "request_hash"}}
    items = list((await db.scalars(select(m.OrderItem).where(m.OrderItem.order_id == order.id).order_by(m.OrderItem.id))).all())
    payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
    result.update(payment_id=payment.id if payment else None, payment_status=payment.status if payment else None, items=[s.OrderItemOut.model_validate(i).model_dump() for i in items])
    if actor.role == "BARISTA":
        for key in ("customer_id", "address_snapshot", "subtotal", "order_surcharge", "delivery_fee", "discount", "bonus_spent", "total", "payment_id", "payment_status"):
            result[key] = None
        result["notes"] = ""
        for item in result["items"]:
            item["unit_price"] = None
            item["snapshot"] = {**item["snapshot"], "options": [{k: v for k, v in o.items() if k != "price"} for o in item["snapshot"].get("options", [])]}
    return result
