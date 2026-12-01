import hashlib
import hmac
import secrets
from datetime import timedelta

from fastapi import Depends, Request
from pwdlib import PasswordHash
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import DomainError, require
from app.db.models import Assignment, LoginAttempt, Session, User, now
from app.db.session import database

passwords = PasswordHash.recommended()
_dummy_hash = passwords.hash(secrets.token_urlsafe(32))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def verify_password(password: str, encoded: str | None) -> bool:
    try:
        return passwords.verify(password, encoded or _dummy_hash) and bool(encoded)
    except Exception:
        return False


async def principal(request: Request, db: AsyncSession = Depends(database, scope="function")) -> User:
    raw = request.cookies.get("coffeeup_session", "")
    session = await db.scalar(select(Session).where(Session.token_hash == digest(raw), Session.revoked.is_(False), Session.expires_at > now()))
    require(session is not None, "UNAUTHENTICATED", "Tizimga kiring", 401)
    assert session is not None
    user = await db.get(User, session.user_id)
    require(user is not None and user.active, "UNAUTHENTICATED", "Hisob faol emas", 401)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        token = request.headers.get("X-CSRF-Token", "")
        require(bool(token) and hmac.compare_digest(session.csrf_hash, digest(token)), "CSRF_INVALID", "Xavfsizlik tokeni noto‘g‘ri", 403)
    request.state.auth_session = session
    assert user is not None
    return user


def roles(user: User, *allowed: str) -> None:
    require(user.role in allowed, "FORBIDDEN", "Ruxsat yo‘q", 403)


async def branch_access(db: AsyncSession, user: User, branch_id: str) -> None:
    if user.role == "ADMIN":
        return
    require(user.role in {"OPERATOR", "BARISTA", "WAITER"}, "FORBIDDEN", "Ruxsat yo‘q", 403)
    require(await db.get(Assignment, (user.id, branch_id)) is not None, "FORBIDDEN_BRANCH", "Filialga ruxsat yo‘q", 403)


async def login(db: AsyncSession, login_name: str, password: str, ip: str) -> tuple[User, str, str]:
    key = digest(ip + ":" + login_name.lower())
    await db.execute(insert(LoginAttempt).values(key=key, attempts=0, window_start=now()).on_conflict_do_nothing())
    attempt = await db.scalar(select(LoginAttempt).where(LoginAttempt.key == key).with_for_update())
    assert attempt is not None
    if attempt.window_start < now() - timedelta(minutes=15):
        attempt.attempts = 0
        attempt.window_start = now()
    if attempt.attempts >= settings().login_attempts:
        raise DomainError("RATE_LIMITED", "Keyinroq qayta urinib ko‘ring", 429)
    attempt.attempts += 1
    user = await db.scalar(select(User).where(User.login == login_name.lower()))
    valid = verify_password(password, user.password_hash if user else None)
    if not user or not valid or not user.active:
        await db.commit()
        raise DomainError("INVALID_CREDENTIALS", "Login yoki parol noto‘g‘ri", 401)
    attempt.attempts = 0
    token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    db.add(Session(user_id=user.id, token_hash=digest(token), csrf_hash=digest(csrf), expires_at=now() + timedelta(hours=settings().session_hours)))
    return user, token, csrf


async def revoke_sessions(db: AsyncSession, user_id: str) -> None:
    await db.execute(update(Session).where(Session.user_id == user_id).values(revoked=True))
