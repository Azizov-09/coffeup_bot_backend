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
        result = {"orders": sum(r[1] for r in rows), "collected_revenue": 0, "refunded": 0, "unpaid": 0}
        for status, _, amount in rows:
            result["collected_revenue" if status == "PAID" else "refunded" if status == "REFUNDED" else "unpaid"] += int(amount)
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
                row = grouped.setdefault(key, {"key": key, "orders": 0, "revenue": 0})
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
