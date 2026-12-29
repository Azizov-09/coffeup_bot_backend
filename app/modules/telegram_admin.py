"""Privileged Telegram entry: short-lived bearer links, numeric IDs and audited revocation."""
import hashlib
import re
import secrets
from datetime import timedelta

from sqlalchemy import select, update

from app.core.errors import require
from app.core.security import revoke_sessions
from app.db import models as m
from app.modules import common, orders
from app.modules.common import audit, get


def normalize_username(username: str | None) -> str | None:
    cleaned = (username or "").strip().lstrip("@")
    if not cleaned or not re.fullmatch(r"[A-Za-z0-9_]{3,63}", cleaned):
        return None
    return "@" + cleaned


async def principal(db, telegram_id: int, username: str | None = None) -> m.User:
    actor = await db.scalar(select(m.User).where(m.User.telegram_id == telegram_id))
    require(actor is not None and actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "Administrator ruxsati talab qilinadi", 403)
    assert actor is not None
    normalized = normalize_username(username)
    if normalized is not None and actor.telegram_username != normalized:
        actor.telegram_username = normalized
    return actor


async def _create_link(db, actor: m.User, target: m.User) -> str:
    await db.execute(update(m.AdminLink).where(m.AdminLink.user_id == target.id).values(used=True))
    token = secrets.token_urlsafe(24)
    db.add(m.AdminLink(user_id=target.id, token_hash=hashlib.sha256(token.encode()).hexdigest(), expires_at=m.now()+timedelta(minutes=20)))
    audit(db, actor, "TELEGRAM_LINK_ISSUED", target)
    await db.flush()
    return token


async def issue(db, login: str) -> str:
    await orders.finance_lock(db)
    target = await db.scalar(select(m.User).where(m.User.login == login.lower()).with_for_update())
    require(target is not None and target.active and target.role == "ADMIN", "ADMIN_REQUIRED", "Faol ADMIN hisobini tanlang")
    assert target is not None
    return await _create_link(db, target, target)


async def issue_for_user(db, actor: m.User, user_id: str) -> tuple[m.User, str]:
    require(actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "Administrator ruxsati talab qilinadi", 403)
    await orders.finance_lock(db)
    target = await db.get(m.User, user_id, with_for_update=True)
    require(target is not None and target.active and target.role == "ADMIN", "ADMIN_REQUIRED", "Faol ADMIN hisobini tanlang")
    assert target is not None
    require(target.telegram_id is None, "ADMIN_LINK_UNAVAILABLE", "Bu admin Telegramga allaqachon ulangan", 409)
    return target, await _create_link(db, actor, target)


async def create_invite(db, actor: m.User, name: str) -> tuple[m.User, str]:
    require(actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "Administrator ruxsati talab qilinadi", 403)
    clean_name = name.strip()[:120]
    require(bool(clean_name), "INVALID_NAME", "Admin ismini kiriting")
    await orders.finance_lock(db)
    target = m.User(name=clean_name, role="ADMIN", active=True)
    db.add(target)
    await db.flush()
    await preferences(db, target)
    audit(db, actor, "TELEGRAM_ADMIN_CREATED", target)
    return target, await _create_link(db, actor, target)


async def grant_by_telegram_id(db, actor: m.User, telegram_id: int, *, name: str = "", username: str | None = None) -> m.User:
    require(actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "Administrator ruxsati talab qilinadi", 403)
    require(1 <= telegram_id <= 9_223_372_036_854_775_807, "INVALID_TELEGRAM_ID", "Telegram ID musbat raqam bo‘lishi kerak")
    await orders.finance_lock(db)
    existing = await db.scalar(select(m.User).where(m.User.telegram_id == telegram_id).with_for_update())
    resolved_name = name.strip()[:120]
    normalized_user = normalize_username(username)
    if existing is not None:
        if existing.role == "ADMIN":
            require(not existing.active, "ALREADY_ADMIN", "Bu Telegram ID allaqachon faol admin", 409)
            existing.active = True
            if resolved_name:
                existing.name = resolved_name
            if normalized_user is not None:
                existing.telegram_username = normalized_user
            existing.version += 1
            await preferences(db, existing)
            audit(db, actor, "TELEGRAM_ADMIN_REACTIVATED", existing, telegram_id=telegram_id)
            await db.flush()
            return existing
        require(existing.role == "CUSTOMER", "LINK_CONFLICT", "Bu Telegram ID boshqa xodimga ulangan", 409)
        if not resolved_name and existing.name and existing.name != "Mijoz":
            resolved_name = existing.name[:120]
        existing.telegram_id = None
        existing.telegram_username = None
        existing.version += 1
        audit(db, actor, "TELEGRAM_CUSTOMER_DETACHED", existing)
        await db.flush()
    target = m.User(
        name=resolved_name or f"Admin {telegram_id}",
        role="ADMIN",
        active=True,
        telegram_id=telegram_id,
        telegram_username=normalized_user,
    )
    db.add(target)
    await db.flush()
    await preferences(db, target)
    audit(db, actor, "TELEGRAM_ADMIN_ADDED", target, telegram_id=telegram_id)
    await db.flush()
    return target


async def grant_by_telegram_username(
    db, actor: m.User, username: str, *, name: str = ""
) -> m.User:
    normalized = normalize_username(username)
    require(normalized is not None, "INVALID_USERNAME", "Telegram username noto‘g‘ri")
    matches = (
        await db.scalars(
            select(m.User)
            .where(m.User.telegram_username == normalized, m.User.telegram_id.is_not(None))
            .with_for_update()
        )
    ).all()
    require(bool(matches), "TELEGRAM_USERNAME_NOT_FOUND", "Bu username botga hali tanish emas. U odam botga /start yuborsin yoki taklif havolasidan foydalaning.", 404)
    require(len(matches) == 1, "TELEGRAM_USERNAME_AMBIGUOUS", "Username bo‘yicha bir nechta akkaunt topildi. Telegram ID yoki taklif havolasidan foydalaning.", 409)
    target = matches[0]
    return await grant_by_telegram_id(
        db, actor, target.telegram_id, name=name, username=normalized
    )


async def redeem(db, token: str, telegram_id: int, username: str | None = None) -> m.User:
    await orders.finance_lock(db)
    link = await db.scalar(select(m.AdminLink).where(m.AdminLink.token_hash == hashlib.sha256(token.encode()).hexdigest()).with_for_update())
    require(link is not None and not link.used and link.expires_at > m.now(), "LINK_EXPIRED", "Ulash havolasi eskirgan yoki ishlatilgan", 403)
    assert link is not None
    actor = await db.get(m.User, link.user_id, with_for_update=True)
    require(actor is not None and actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "ADMIN hisob faol emas", 403)
    assert actor is not None
    require(actor.telegram_id in {None, telegram_id}, "ALREADY_LINKED", "Avval eski Telegram ulanishini bekor qiling", 409)
    previous = await db.scalar(select(m.User).where(m.User.telegram_id == telegram_id))
    if previous and previous.id != actor.id:
        require(previous.role == "CUSTOMER", "LINK_CONFLICT", "Telegram boshqa xodimga ulangan", 409)
        previous.telegram_id = None
        previous.telegram_username = None
        previous.version += 1
        audit(db, actor, "TELEGRAM_CUSTOMER_DETACHED", previous)
        await db.flush()
    actor.telegram_id = telegram_id
    actor.telegram_username = normalize_username(username)
    actor.version += 1
    link.used = True
    await preferences(db, actor)
    audit(db, actor, "TELEGRAM_ADMIN_LINKED", actor, telegram_id=telegram_id)
    await db.flush()
    return actor


async def _unlink_target(db, target: m.User, actor: m.User) -> m.User:
    target.telegram_id = None
    target.telegram_username = None
    target.version += 1
    await db.execute(update(m.AdminLink).where(m.AdminLink.user_id == target.id).values(used=True))
    audit(db, actor, "TELEGRAM_ADMIN_UNLINKED", target)
    await db.flush()
    return target


async def unlink(db, login: str) -> None:
    await orders.finance_lock(db)
    actor = await db.scalar(select(m.User).where(m.User.login == login.lower()).with_for_update())
    require(actor is not None and actor.role == "ADMIN", "ADMIN_REQUIRED", "ADMIN hisobini tanlang")
    assert actor is not None
    await _unlink_target(db, actor, actor)


async def unlink_user(db, user_id: str, *, actor: m.User | None = None) -> m.User:
    await orders.finance_lock(db)
    target = await db.get(m.User, user_id, with_for_update=True)
    require(target is not None and target.role == "ADMIN", "ADMIN_REQUIRED", "ADMIN hisobini tanlang")
    assert target is not None
    return await _unlink_target(db, target, actor or target)


async def remove_admin(db, actor: m.User, target_id: str, version: int) -> m.User:
    require(actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "Administrator ruxsati talab qilinadi", 403)
    require(target_id != actor.id, "SELF_MODIFICATION", "O‘z admin huquqingizni olib tashlay olmaysiz", 409)
    await orders.finance_lock(db)
    target = await get(db, m.User, target_id, True)
    require(target.role == "ADMIN", "ADMIN_REQUIRED", "ADMIN hisobini tanlang")
    common.version(target, version)
    target.telegram_id = None
    target.telegram_username = None
    if target.login is None:
        target.active = False
    await db.execute(update(m.AdminLink).where(m.AdminLink.user_id == target.id).values(used=True))
    await revoke_sessions(db, target.id)
    audit(db, actor, "TELEGRAM_ADMIN_REMOVED", target)
    await db.flush()
    return target


async def preferences(db, actor: m.User) -> m.AdminPreference:
    entity = await db.get(m.AdminPreference, actor.id)
    if entity is None:
        entity = m.AdminPreference(user_id=actor.id)
        db.add(entity)
        await db.flush()
    return entity
