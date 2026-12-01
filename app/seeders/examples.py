from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import PaymentMethod
from app.db import models as m
from app.modules import customers, orders, payments
from app.modules import schemas as s
from app.seeders.base import ensure

NOTE = "DEMO SEED — sinov buyurtmasi, haqiqiy savdo emas"
STAGES = {
    "new": [], "accepted": ["accept"], "preparing": ["accept", "start-preparation"],
    "ready": ["accept", "start-preparation", "mark-ready"],
    "completed": ["accept", "start-preparation", "mark-ready", "complete"],
    "cancelled": ["cancel"],
}


async def seed(db: AsyncSession, ids: dict[str, str], users: dict[str, m.User]) -> None:
    operator, customer = users["demo_operator"], users["demo_customer"]
    await ensure(db, "promo:demo10", m.Promo, {"code": "DEMO10", "kind": "PERCENT", "value": 10,
        "minimum_order": 25000, "usage_limit": 1000, "expires_at": datetime(2100, 1, 1, tzinfo=UTC)}, m.Promo.code == "DEMO10")
    for index, (stage, actions) in enumerate(STAGES.items()):
        key = "demo-seed:v1:"+stage
        existing = await db.scalar(select(m.Order).where(m.Order.customer_id == customer.id, m.Order.idempotency_key == key))
        if existing:
            continue
        product = "latte" if index % 2 else "americano"
        body = s.Checkout(customer_id=customer.id, branch_id=ids["branch"], fulfillment="PICKUP", payment_method=PaymentMethod.CASH,
            items=[s.CartItemIn(product_id=ids[product], size="M", temperature="HOT", quantity=1 + index % 2)], notes=NOTE)
        body.expected_total = (await orders.price(db, customer, body)).total
        order = await orders.checkout(db, operator, body, key)
        if stage in {"ready", "completed"}:
            payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
            assert payment is not None
            await payments.act(db, operator, payment.id, "confirm-cash", s.PaymentAction(version=payment.version, amount=payment.amount, reason=NOTE), key+":cash")
        for action in actions:
            actor = users["demo_barista"] if action in {"start-preparation", "mark-ready"} else operator
            await orders.transition(db, actor, order.id, action, s.Action(version=order.version, reason=NOTE))
        if stage == "completed":
            await customers.execute("reviews", "create", db, customer, body=s.ReviewIn(order_id=order.id, rating=5, text="Demo: kofe juda yoqdi!"))
    await ensure(db, "support:sample", m.Support, {"user_id": customer.id, "text": "Demo murojaat: buyurtmamni olib ketish vaqtini aniqlashtirmoqchiman."})
    await ensure(db, "campaign:sample", m.Campaign, {"name": "Demo — yangi kofe menyusi", "text": "☕ Yangi kofe menyusi bilan tanishing!"})
    if not await db.get(m.Favorite, (customer.id, ids["latte"])):
        db.add(m.Favorite(user_id=customer.id, product_id=ids["latte"]))
