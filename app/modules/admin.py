from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import require
from app.core.security import passwords, revoke_sessions
from app.db import models as m
from app.modules import files, orders
from app.modules.common import audit, get, paginate, version

LIST_MODELS: dict[str, Any] = {"employees": m.User, "customers": m.User, "bonuses": m.BonusTransaction, "referrals": m.Referral, "campaigns": m.Campaign, "reviews": m.Review, "support": m.Support, "audit": m.Audit}


def customer_scope(actor: m.User):
    stmt = select(m.User.id).where(m.User.role == "CUSTOMER")
    if actor.role != "ADMIN":
        stmt = stmt.where(m.User.id.in_(select(m.Order.customer_id).where(m.Order.branch_id.in_(select(m.Assignment.branch_id).where(m.Assignment.user_id == actor.id)))))
    return stmt


async def customer_access(db: AsyncSession, actor: m.User, identity: str):
    require(await db.scalar(customer_scope(actor).where(m.User.id == identity)) is not None, "FORBIDDEN", "Mijozga ruxsat yo‘q", 403)
    return await get(db, m.User, identity)


async def list_entities(resource: str, db: AsyncSession, actor: m.User, **kwargs: Any):
    model = LIST_MODELS[resource]
    stmt = select(model)
    if resource == "employees":
        stmt = stmt.where(m.User.role != "CUSTOMER")
    if resource == "customers":
        stmt = stmt.where(m.User.id.in_(customer_scope(actor)))
    if resource == "support":
        if actor.role == "CUSTOMER":
            stmt = stmt.where(m.Support.user_id == actor.id)
        elif actor.role != "ADMIN":
            stmt = stmt.where(m.Support.user_id.in_(customer_scope(actor)))
    if kwargs.get("search"):
        field = getattr(model, "name", None)
        if field is not None:
            stmt = stmt.where(field.ilike("%" + kwargs["search"] + "%"))
    if kwargs.get("status") and hasattr(model, "closed"):
        require(kwargs["status"] in {"open", "closed"}, "INVALID_FILTER", "Filtr noto‘g‘ri")
        stmt = stmt.where(model.closed.is_(kwargs["status"] == "closed"))
    sort = kwargs.get("sort", "-created_at")
    field = getattr(model, sort.lstrip("-"), model.created_at)
    stmt = stmt.order_by(field.desc() if sort.startswith("-") else field.asc(), model.id)
    return await paginate(db, stmt, kwargs.get("page", 1), kwargs.get("page_size", 25))


async def assignments(db: AsyncSession, employee: m.User, branch_ids: list[str]) -> None:
    require(len(set(branch_ids)) == len(branch_ids), "DUPLICATE_BRANCH", "Filiallar takrorlangan")
    if employee.role in {"OPERATOR", "BARISTA", "WAITER"}:
        require(bool(branch_ids), "BRANCH_REQUIRED", "Kamida bitta filial tanlang")
    for identity in branch_ids:
        branch = await get(db, m.Branch, identity)
        require(branch.active, "BRANCH_ARCHIVED", "Filial faol emas")
    await db.execute(delete(m.Assignment).where(m.Assignment.user_id == employee.id))
    for identity in branch_ids:
        db.add(m.Assignment(user_id=employee.id, branch_id=identity))


async def execute(resource: str, action: str, db: AsyncSession, actor: m.User,
                  id: str = "", body: Any = None, **kwargs: Any) -> Any:
    if resource in LIST_MODELS and action == "list":
        return await list_entities(resource, db, actor, **kwargs)
    if resource == "customers":
        customer = await customer_access(db, actor, id)
        if action == "get":
            return customer
        if action == "update":
            customer = await get(db, m.User, id, True)
            version(customer, body.version)
            for key, value in body.model_dump(exclude={"version"}).items():
                setattr(customer, key, value)
            audit(db, actor, "CUSTOMER_UPDATED", customer)
            return customer
        if action == "bonuses":
            return await paginate(db, select(m.BonusTransaction).where(m.BonusTransaction.user_id == id).order_by(m.BonusTransaction.created_at.desc()), kwargs["page"], kwargs["page_size"])
    if resource == "employees":
        await orders.finance_lock(db)
        if action == "create":
            employee = m.User(name=body.name, login=body.login.lower(), password_hash=passwords.hash(body.password), role=body.role)
            db.add(employee)
            await db.flush()
            await assignments(db, employee, body.branch_ids)
        else:
            employee = await get(db, m.User, id, True)
            require(employee.role != "CUSTOMER", "INVALID_EMPLOYEE", "Xodim topilmadi", 404)
            require(employee.id != actor.id, "SELF_MODIFICATION", "O‘z huquqlaringizni bu yerda o‘zgartira olmaysiz", 409)
            version(employee, body.version)
            if action == "deactivate":
                employee.active = False
            else:
                employee.name = body.name
                employee.role = body.role
                await assignments(db, employee, body.branch_ids)
            await revoke_sessions(db, employee.id)
        audit(db, actor, "EMPLOYEE_" + action.upper(), employee)
        return {"ok": True} if action == "deactivate" else employee
    if resource == "settings":
        entity = await get(db, m.SystemSetting, "global", action == "update")
        if action == "update":
            await orders.finance_lock(db)
            version(entity, body.version)
            entity.bonus_percent = body.bonus_percent
            entity.referral_reward = body.referral_reward
            if "contact_phone" in body.model_fields_set:
                entity.contact_phone = body.contact_phone
            audit(db, actor, "SETTINGS_UPDATED", entity)
        return entity
    if resource == "payment_settings":
        if action == "list":
            return [setting_out(entity) for entity in (await db.scalars(select(m.PaymentSetting).order_by(m.PaymentSetting.method))).all()]
        if action == "qr_file":
            from fastapi.responses import FileResponse
            entity = await get(db, m.PaymentSetting, id)
            require(bool(entity.qr_path), "NOT_FOUND", "QR mavjud emas", 404)
            path = files.resolve(entity.qr_path)
            return FileResponse(path, filename="payment-qr"+path.suffix)
        validated = await files.validate(kwargs["file"], True) if action == "qr" else None
        await orders.finance_lock(db)
        entity = await get(db, m.PaymentSetting, id, True)
        version(entity, body.version if body else kwargs["version"])
        if action == "qr":
            require(entity.method == "QR_TRANSFER", "INVALID_METHOD", "QR to‘lov usulini tanlang")
            assert validated is not None
            entity.qr_path = files.store(validated[0], validated[2])[0]
        else:
            if entity.method == "CARD_TRANSFER" and body.active:
                card_number = (
                    body.card_number
                    if "card_number" in body.model_fields_set
                    else entity.card_number
                )
                recipient = (
                    body.recipient
                    if "recipient" in body.model_fields_set
                    else entity.recipient
                )
                require(
                    len(card_number) == 16
                    and card_number.isascii()
                    and card_number.isdigit(),
                    "CARD_NUMBER_REQUIRED",
                    "Kartaga o‘tkazma uchun 16 xonali karta raqamini kiriting",
                )
                require(
                    bool(recipient.strip()),
                    "CARD_RECIPIENT_REQUIRED",
                    "Kartaga o‘tkazma uchun qabul qiluvchi ism-familiyasini kiriting",
                )
            elif entity.method == "QR_TRANSFER" and body.active:
                require(
                    bool(entity.qr_path),
                    "QR_REQUIRED",
                    "QR orqali o‘tkazmani yoqishdan oldin QR rasmini yuklang",
                )
            updates = body.model_dump(exclude={"version"}, exclude_unset=True)
            allowed_fields = {"active"}
            if entity.method == "CARD_TRANSFER":
                allowed_fields.update({"recipient", "card_number"})
            for key, value in updates.items():
                if key not in allowed_fields:
                    continue
                if key == "recipient":
                    value = value.strip()
                setattr(entity, key, value)
        audit(db, actor, "PAYMENT_DESTINATION_UPDATED", entity, method=entity.method)
        return setting_out(entity)
    if resource == "campaigns":
        if action == "create":
            entity = m.Campaign(**body.model_dump())
            db.add(entity)
            await db.flush()
        else:
            require(settings().environment == "production" and bool(settings().bot_token), "CAMPAIGNS_DISABLED", "Rivojlantirish muhitida reklama yuborilmaydi", 409)
            await orders.finance_lock(db)
            entity = await get(db, m.Campaign, id, True)
            if entity.sent_at:
                return entity
            version(entity, body.version)
            for user in (await db.scalars(select(m.User).where(m.User.active.is_(True), m.User.role == "CUSTOMER", m.User.marketing_consent.is_(True), m.User.telegram_id.is_not(None)))).all():
                db.add(m.Notification(user_id=user.id, text=entity.text, campaign_id=entity.id))
            entity.sent_at = m.now()  # Queued timestamp; actual per-recipient status is in notifications.
        audit(db, actor, "CAMPAIGN_" + action.upper(), entity)
        return entity
    if resource == "support":
        entity = await get(db, m.Support, id, action != "get")
        if actor.role == "CUSTOMER":
            require(entity.user_id == actor.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
        elif actor.role != "ADMIN":
            await customer_access(db, actor, entity.user_id)
        if action == "get":
            return entity
        require(not entity.closed, "SUPPORT_CLOSED", "Murojaat yopilgan", 409)
        version(entity, body.version)
        if action == "close":
            entity.closed = True
        else:
            entity.replies = [*entity.replies, {"actor_id": actor.id, "text": body.text, "created_at": m.now().isoformat()}]
            db.add(m.Notification(user_id=entity.user_id, text="Yordam xizmati: " + body.text))
        audit(db, actor, "SUPPORT_" + action.upper(), entity)
        return entity
    raise ValueError(resource + "." + action)


def setting_out(entity: m.PaymentSetting) -> dict[str, Any]:
    return {"id": entity.id, "created_at": entity.created_at, "version": entity.version, "method": entity.method, "recipient": entity.recipient, "card_number": entity.card_number, "active": entity.active, "qr_url": f"/api/v1/payment-settings/{entity.id}/qr-file" if entity.qr_path else None}
