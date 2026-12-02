import csv
import io
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.core.security import branch_access
from app.db import models as m
from app.modules import orders


def date_filters(stmt, model, date_from=None, date_to=None):
    if date_from and date_to:
        require(date_from <= date_to, "INVALID_DATE_RANGE", "Sana oralig‘i noto‘g‘ri")
    tz = ZoneInfo("Asia/Tashkent")
    if date_from:
        stmt = stmt.where(model.created_at >= datetime.combine(date_from, time.min, tz).astimezone(UTC))
    if date_to:
        stmt = stmt.where(model.created_at < datetime.combine(date_to + timedelta(days=1), time.min, tz).astimezone(UTC))
    return stmt


async def execute(action: str, db: AsyncSession, actor: m.User, **kwargs: Any) -> Any:
    stmt = orders.visible_orders(actor)
    if kwargs.get("branch_id"):
        await branch_access(db, actor, kwargs["branch_id"])
        stmt = stmt.where(m.Order.branch_id == kwargs["branch_id"])
    stmt = date_filters(stmt, m.Order, kwargs.get("date_from"), kwargs.get("date_to"))
    selected = stmt.with_only_columns(m.Order.id)
    if action in {"summary", "dashboard"}:
        rows = (await db.execute(select(m.Payment.status, func.count(m.Payment.id), func.coalesce(func.sum(m.Payment.amount), 0)).where(m.Payment.order_id.in_(selected)).group_by(m.Payment.status))).all()
        result: dict[str, Any] = {"orders": sum(r[1] for r in rows), "collected_revenue": 0, "refunded": 0, "unpaid": 0, "paid_orders": 0, "order_status_counts": {status: 0 for status in orders.TRANSITIONS}, "payment_method_revenue": {method: 0 for method in ("CASH", "CARD_TRANSFER", "QR_TRANSFER")}}
        for status, count, amount in rows:
            result["collected_revenue" if status == "PAID" else "refunded" if status == "REFUNDED" else "unpaid"] += int(amount)
            if status == "PAID":
                result["paid_orders"] = count
        result["average_order_value"] = result["collected_revenue"] // result["paid_orders"] if result["paid_orders"] else 0
        for status, count in (await db.execute(select(m.Order.status, func.count()).where(m.Order.id.in_(selected)).group_by(m.Order.status))).all():
            result["order_status_counts"][status] = count
        for method, amount in (await db.execute(select(m.Payment.method, func.sum(m.Payment.amount)).where(m.Payment.order_id.in_(selected), m.Payment.status == "PAID").group_by(m.Payment.method))).all():
            result["payment_method_revenue"][method] = int(amount)
        result["active_customers"] = int(await db.scalar(select(func.count(func.distinct(m.Order.customer_id))).where(m.Order.id.in_(selected), m.Order.status != "CANCELLED")) or 0)
        discount, bonus, surcharge = (await db.execute(select(func.coalesce(func.sum(m.Order.discount), 0), func.coalesce(func.sum(m.Order.bonus_spent), 0), func.coalesce(func.sum(m.Order.order_surcharge), 0)).join(m.Payment, m.Payment.order_id == m.Order.id).where(m.Order.id.in_(selected), m.Payment.status == "PAID"))).one()
        result.update(discount_total=int(discount), bonus_spent_total=int(bonus), order_surcharge_total=int(surcharge))
        return result
    paid = select(m.Order).join(m.Payment, m.Payment.order_id == m.Order.id).where(m.Order.id.in_(selected), m.Payment.status == "PAID")
    paid_orders = (await db.scalars(paid.order_by(m.Order.id))).all()
    grouped: dict[str, dict[str, Any]] = {}
    for order in paid_orders:
        if action == "products":
            items = (await db.scalars(select(m.OrderItem).where(m.OrderItem.order_id == order.id).order_by(m.OrderItem.id))).all()
            # Allocate discount/bonus proportionally; last line gets rounding remainder.
            net_products = max(0, order.total - order.delivery_fee - order.order_surcharge)
            remaining = net_products
            seen: set[str] = set()
            for index, item in enumerate(items):
                amount = remaining if index == len(items) - 1 else net_products * item.unit_price * item.quantity // order.subtotal
                remaining -= amount
                key = item.product_id
                row = grouped.setdefault(key, {"key": key, "orders": 0, "revenue": 0, "quantity": 0})
                row["quantity"] += item.quantity
                if key not in seen:
                    row["orders"] += 1
                    seen.add(key)
                row["revenue"] += amount
        else:
            key = order.branch_id if action == "branches" else order.created_at.astimezone(ZoneInfo("Asia/Tashkent")).date().isoformat()
            row = grouped.setdefault(key, {"key": key, "orders": 0, "revenue": 0})
            row["orders"] += 1
            row["revenue"] += order.total
    result_rows = [grouped[key] for key in sorted(grouped)]
    if action == "export":
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(["date", "orders", "collected_revenue_uzs"])
        for row in result_rows:
            writer.writerow([row["key"], row["orders"], row["revenue"]])
        return Response(stream.getvalue().encode("utf-8-sig"), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="revenue.csv"'})
    return result_rows
