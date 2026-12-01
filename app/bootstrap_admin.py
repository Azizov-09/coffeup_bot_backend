"""Create the explicitly configured Render administrator once, preserving edits."""
import asyncio
import os
import re

from sqlalchemy import select

from app.cli import admin
from app.core.errors import require
from app.db import models as m
from app.db.session import SessionFactory, engine


async def bootstrap() -> None:
    login = os.environ["BOOTSTRAP_ADMIN_LOGIN"].lower()
    password = os.environ["BOOTSTRAP_ADMIN_PASSWORD"]
    require(re.fullmatch(r"[a-z0-9_.-]{3,80}", login) is not None, "INVALID_LOGIN", "Administrator loginini tekshiring")
    require(12 <= len(password) <= 128, "WEAK_PASSWORD", "Administrator paroli 12–128 belgi bo‘lsin")
    async with SessionFactory() as db:
        existing = await db.scalar(select(m.User).where(m.User.login == login))
        if existing:
            require(existing.role == "ADMIN", "LOGIN_CONFLICT", "Bu login administratorga tegishli emas")
            print("Administrator already exists; password and active status preserved.")
            return
    await admin(login, "Administrator", password)


if __name__ == "__main__":
    async def main() -> None:
        try:
            await bootstrap()
        finally:
            await engine.dispose()

    try:
        asyncio.run(main())
    except Exception as exc:
        raise SystemExit("Administrator bootstrap failed ("+type(exc).__name__+"). Secrets suppressed.") from None
