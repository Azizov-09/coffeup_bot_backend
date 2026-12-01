import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.core.security import passwords
from app.db import models as m
from app.seeders.base import ensure, identity

ACCOUNTS = [
    ("demo_admin", "Administrator (demo)", "ADMIN"),
    ("demo_waiter", "Ofitsiant (demo)", "WAITER"),
    ("demo_operator", "Operator (demo)", "OPERATOR"),
    ("demo_barista", "Barista (demo)", "BARISTA"),
    ("demo_customer", "Aziza (demo)", "CUSTOMER"),
    ("demo_customer_2", "Javohir (demo)", "CUSTOMER"),
]


async def seed(db: AsyncSession, branch_id: str, credentials: dict[str, Any]) -> dict[str, m.User]:
    users = {}
    accounts = {a["login"]: a for a in credentials.get("accounts", [])}
    for login, name, role in ACCOUNTS:
        key = "user:"+login
        record = await db.get(m.SeedRecord, key)
        existing = await db.scalar(select(m.User).where(m.User.login == login))
        require(record is not None or existing is None or existing.id == identity(key), "SEED_LOGIN_CONFLICT", f"Login boshqa hisobga tegishli: {login}")
        is_new = record is None and existing is None
        password = secrets.token_urlsafe(24) if is_new else None
        user = await ensure(db, key, m.User, {"login": login, "name": name, "role": role, "password_hash": passwords.hash(password) if password else None})
        if password:
            accounts[login] = {"login": login, "password": password, "role": role, "user_id": user.id, "branch_id": branch_id}
        if is_new and role == "CUSTOMER":
            user.phone = "+998000001101" if login == "demo_customer" else "+998000001102"
        if is_new and role != "CUSTOMER" and not await db.get(m.Assignment, (user.id, branch_id)):
            db.add(m.Assignment(user_id=user.id, branch_id=branch_id))
        users[login] = user
        await db.flush()
    credentials["environment"] = "development"
    credentials["accounts"] = list(accounts.values())
    return users
