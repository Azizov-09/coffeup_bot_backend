import re

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.db import models as m


async def customer(db: AsyncSession, telegram_id: int, name: str, referral: str | None = None) -> m.User:
    existing = await db.scalar(select(m.User).where(m.User.telegram_id == telegram_id))
    if existing:
        require(existing.active and existing.role == "CUSTOMER", "BOT_ACCESS_DENIED", "Hisobga ruxsat yo‘q", 403)
        return existing
    identity = m.uid()
    await db.execute(insert(m.User).values(id=identity, telegram_id=telegram_id, name=name[:120] or "Mijoz", role="CUSTOMER", active=True, marketing_consent=False, bonus_balance=0, created_at=m.now(), version=1).on_conflict_do_nothing(index_elements=[m.User.telegram_id]))
    user = await db.scalar(select(m.User).where(m.User.telegram_id == telegram_id))
    assert user is not None
    if user.id == identity and referral and referral != user.id:
        referrer = await db.get(m.User, referral)
        if referrer and referrer.active and referrer.role == "CUSTOMER":
            db.add(m.Referral(referrer_id=referrer.id, customer_id=user.id))
    return user


async def remember_username(db: AsyncSession, telegram_id: int, username: str | None) -> None:
    cleaned = (username or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,63}", cleaned):
        return
    user = await db.scalar(
        select(m.User).where(m.User.telegram_id == telegram_id, m.User.role == "CUSTOMER")
    )
    if user is not None:
        user.telegram_username = "@" + cleaned
