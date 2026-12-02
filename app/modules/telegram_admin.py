"""Privileged Telegram entry: short-lived bearer links, numeric IDs and audited revocation."""
import hashlib
import re
import secrets
from datetime import timedelta

from sqlalchemy import select, update

from app.core.errors import require
from app.db import models as m
from app.modules import orders
from app.modules.common import audit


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


async def issue(db, login: str) -> str:
    await orders.finance_lock(db)
    actor = await db.scalar(select(m.User).where(m.User.login == login.lower()).with_for_update())
    require(actor is not None and actor.active and actor.role == "ADMIN", "ADMIN_REQUIRED", "Faol ADMIN hisobini tanlang")
    assert actor is not None
    await db.execute(update(m.AdminLink).where(m.AdminLink.user_id == actor.id).values(used=True))
    token = secrets.token_urlsafe(24)
    db.add(m.AdminLink(user_id=actor.id, token_hash=hashlib.sha256(token.encode()).hexdigest(), expires_at=m.now()+timedelta(minutes=10)))
    audit(db, actor, "TELEGRAM_LINK_ISSUED", actor)
    await db.flush()
    return token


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
    audit(db, actor, "TELEGRAM_ADMIN_LINKED", actor, telegram_id=telegram_id)
    await db.flush()
    return actor


async def unlink(db, login: str) -> None:
    await orders.finance_lock(db)
    actor = await db.scalar(select(m.User).where(m.User.login == login.lower()).with_for_update())
    require(actor is not None and actor.role == "ADMIN", "ADMIN_REQUIRED", "ADMIN hisobini tanlang")
    assert actor is not None
    actor.telegram_id = None
    actor.telegram_username = None
    actor.version += 1
    await db.execute(update(m.AdminLink).where(m.AdminLink.user_id == actor.id).values(used=True))
    audit(db, actor, "TELEGRAM_ADMIN_UNLINKED", actor)
    await db.flush()


async def preferences(db, actor: m.User) -> m.AdminPreference:
    entity = await db.get(m.AdminPreference, actor.id)
    if entity is None:
        entity = m.AdminPreference(user_id=actor.id)
        db.add(entity)
        await db.flush()
    return entity
