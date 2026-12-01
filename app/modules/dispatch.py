"""Application service routing; API role checks remain explicit in the contract registry."""
from typing import Any

from fastapi import Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError, require
from app.core.security import principal
from app.db import models as m
from app.modules import admin, auth, catalog, customers, files, orders, payments, reports
from app.modules.common import audit, get, paginate, version


async def execute(operation: str, request: Request, response: Response, db: AsyncSession,
                  actor: m.User | None = None, **kwargs: Any) -> Any:
    resource, action = operation.split(".", 1)
    body: Any = kwargs.get("body")
    identity: Any = kwargs.get("id")
    if resource == "auth":
        return await auth.execute(action, request, response, db, actor, body)
    if resource in catalog.MODELS:
        if actor is None and kwargs.get("status") == "archived":
            actor = await principal(request, db)
        return await catalog.execute(resource, action, db, actor, **kwargs)
    if resource == "geo":
        return await catalog.nearest(db, kwargs["latitude"], kwargs["longitude"])
    assert actor is not None
    if resource in {"cart", "addresses", "favorites"} or (resource in {"reviews", "support"} and action == "create"):
        return await customers.execute(resource, action, db, actor, **kwargs)
    if resource == "orders":
        if action == "quote":
            await orders.finance_lock(db)
            return await orders.price(db, await orders.customer_for(db, actor, body), body)
        if action == "create":
            order = await orders.checkout(db, actor, body, kwargs["idempotency_key"])
            return await orders.serialize(db, actor, order)
        if action == "repeat":
            return await customers.repeat(db, actor, identity)
        if action == "list":
            stmt = orders.visible_orders(actor)
            stmt = await filter_orders(db, actor, stmt, kwargs)
            result = await paginate(db, stmt, kwargs["page"], kwargs["page_size"])
            result["items"] = [await orders.serialize(db, actor, order) for order in result["items"]]
            return result
        if action in orders.ACTIONS:
            return await orders.serialize(db, actor, await orders.transition(db, actor, identity, action, body))
        order = await get(db, m.Order, identity)
        await orders.access(db, actor, order)
        if action == "history":
            return list((await db.scalars(select(m.OrderHistory).where(m.OrderHistory.order_id == identity).order_by(m.OrderHistory.created_at, m.OrderHistory.id))).all())
        if action == "update":
            await orders.finance_lock(db)
            order = await get(db, m.Order, identity, True)
            require(order.status in {"NEW", "ACCEPTED"}, "ORDER_NOT_EDITABLE", "Buyurtmani tahrirlab bo‘lmaydi", 409)
            # Price-affecting edits are intentionally not accepted; notes/ETA only.
            version(order, body.version)
            order.notes = body.notes
            order.estimated_minutes = body.estimated_minutes
            audit(db, actor, "ORDER_EDITED", order)
        return await orders.serialize(db, actor, order)
    if resource == "payments":
        if action == "list":
            selected = orders.visible_orders(actor).with_only_columns(m.Order.id)
            stmt = select(m.Payment).where(m.Payment.order_id.in_(selected))
            if kwargs.get("branch_id"):
                await orders.branch_access(db, actor, kwargs["branch_id"])
                stmt = stmt.where(m.Payment.order_id.in_(select(m.Order.id).where(m.Order.branch_id == kwargs["branch_id"])))
            if kwargs.get("status"):
                from app.core.enums import PaymentStatus
                require(kwargs["status"] in set(PaymentStatus), "INVALID_FILTER", "Holat noto‘g‘ri")
                stmt = stmt.where(m.Payment.status == kwargs["status"])
            stmt = reports.date_filters(stmt, m.Payment, kwargs.get("date_from"), kwargs.get("date_to"))
            result = await paginate(db, stmt.order_by(m.Payment.created_at.desc(), m.Payment.id), kwargs["page"], kwargs["page_size"])
            result["items"] = [payments.serialize(payment) for payment in result["items"]]
            return result
        if action == "file":
            receipt = await get(db, m.Receipt, identity)
            payment = await get(db, m.Payment, receipt.payment_id)
            await payments.access(db, actor, payment)
            return FileResponse(files.resolve(receipt.path), filename="receipt." + ("pdf" if receipt.content_type == "application/pdf" else "jpg" if receipt.content_type == "image/jpeg" else "png"), media_type=receipt.content_type)
        if action in {"approve", "reject", "confirm-cash", "refund"}:
            return await payments.act(db, actor, identity, action, body, kwargs["idempotency_key"])
        if action == "upload":
            return await payments.upload(db, actor, identity, kwargs["file"])
        payment = await get(db, m.Payment, identity)
        await payments.access(db, actor, payment)
        if action == "receipts":
            return list((await db.scalars(select(m.Receipt).where(m.Receipt.payment_id == identity).order_by(m.Receipt.created_at.desc()))).all())
        if action == "qr_file":
            path = payment.destination_snapshot.get("qr_path")
            require(bool(path), "NOT_FOUND", "QR mavjud emas", 404)
            target = files.resolve(path)
            return FileResponse(target, filename="payment-qr"+target.suffix)
        return payments.serialize(payment)
    if resource == "customers" and action in {"orders", "bonuses"}:
        await admin.customer_access(db, actor, identity)
        if action == "orders":
            stmt = await filter_orders(db, actor, orders.visible_orders(actor).where(m.Order.customer_id == identity), kwargs)
            result = await paginate(db, stmt, kwargs["page"], kwargs["page_size"])
            result["items"] = [await orders.serialize(db, actor, order) for order in result["items"]]
            return result
        return await paginate(db, select(m.BonusTransaction).where(m.BonusTransaction.user_id == identity).order_by(m.BonusTransaction.created_at.desc()), kwargs["page"], kwargs["page_size"])
    if resource == "employees":
        return await admin.execute(resource, action, db, actor, **kwargs)
    if resource == "reports":
        return await reports.execute(action, db, actor, **kwargs)
    if resource == "settings":
        entity = await get(db, m.SystemSetting, "global", action == "update")
        if action == "update":
            version(entity, body.version)
            entity.bonus_percent = body.bonus_percent
            entity.referral_reward = body.referral_reward
            audit(db, actor, "SETTINGS_UPDATED", entity)
        return entity
    if resource == "audit":
        stmt = reports.date_filters(select(m.Audit), m.Audit, kwargs.get("date_from"), kwargs.get("date_to"))
        return await paginate(db, stmt.order_by(m.Audit.created_at.desc(), m.Audit.id), kwargs["page"], kwargs["page_size"])
    if resource in {"customers", "payment_settings", "campaigns", "support", "bonuses", "referrals", "reviews"}:
        return await admin.execute(resource, action, db, actor, **kwargs)
    raise DomainError("NOT_IMPLEMENTED", "Bu imkoniyat hali tayyor emas", 501)


async def filter_orders(db: AsyncSession, actor: m.User, stmt, filters: dict[str, Any]):
    from app.core.enums import OrderStatus
    if filters.get("branch_id"):
        if actor.role != "CUSTOMER":
            await orders.branch_access(db, actor, filters["branch_id"])
        stmt = stmt.where(m.Order.branch_id == filters["branch_id"])
    if filters.get("status"):
        require(filters["status"] in set(OrderStatus), "INVALID_FILTER", "Holat noto‘g‘ri")
        stmt = stmt.where(m.Order.status == filters["status"])
    if filters.get("search"):
        stmt = stmt.where(m.Order.number.ilike("%" + filters["search"] + "%"))
    stmt = reports.date_filters(stmt, m.Order, filters.get("date_from"), filters.get("date_to"))
    return stmt.order_by(m.Order.created_at.asc() if filters.get("sort") == "created_at" else m.Order.created_at.desc(), m.Order.id)
