import hmac
import secrets

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import require
from app.core.security import digest, login, passwords, revoke_sessions, verify_password
from app.db import models as m
from app.modules import schemas as s
from app.modules.common import audit


def cookie(response: Response, name: str, value: str, max_age: int = 43200) -> None:
    response.set_cookie(name, value, httponly=True, secure=settings().cookie_secure, samesite="strict", max_age=max_age, path="/")


async def execute(action: str, request: Request, response: Response, db: AsyncSession,
                  actor: m.User | None = None, body=None):
    if action == "csrf":
        raw_session = request.cookies.get("coffeeup_session", "")
        from sqlalchemy import select
        session = await db.scalar(select(m.Session).where(m.Session.token_hash == digest(raw_session), m.Session.revoked.is_(False), m.Session.expires_at > m.now()))
        token = secrets.token_urlsafe(32)
        if session:
            session.csrf_hash = digest(token)
        cookie(response, "coffeeup_login_csrf", token, 1800)
        return {"csrf_token": token}
    if action == "login":
        origin = request.headers.get("origin")
        same_origins = {str(request.base_url).rstrip("/")}
        if settings().cookie_secure and request.base_url.scheme == "http" and request.base_url.netloc:
            same_origins.add(f"https://{request.base_url.netloc}")
        require(origin is None or origin in settings().allowed_origins or origin in same_origins, "ORIGIN_INVALID", "Manbaga ruxsat yo‘q", 403)
        token = request.headers.get("X-CSRF-Token", "")
        require(len(token) >= 32 and hmac.compare_digest(token, request.cookies.get("coffeeup_login_csrf", "")), "CSRF_INVALID", "Avval xavfsizlik tokenini oling", 403)
        user, raw, csrf = await login(db, body.login, body.password, request.client.host if request.client else "unknown")
        from sqlalchemy import select
        previous = await db.scalar(select(m.Session).where(m.Session.token_hash == digest(request.cookies.get("coffeeup_session", ""))))
        if previous:
            previous.revoked = True
        cookie(response, "coffeeup_session", raw)
        response.delete_cookie("coffeeup_login_csrf", path="/")
        # The frontend obtains a session-bound CSRF token via GET /auth/csrf after login.
        audit(db, user, "LOGIN", user)
        return s.UserOut.model_validate(user)
    assert actor is not None
    if action == "me":
        return actor
    if action == "logout":
        request.state.auth_session.revoked = True
        response.delete_cookie("coffeeup_session", path="/")
        audit(db, actor, "LOGOUT", actor)
    if action == "password":
        require(verify_password(body.current_password, actor.password_hash), "INVALID_PASSWORD", "Joriy parol noto‘g‘ri", 400)
        actor.password_hash = passwords.hash(body.new_password)
        actor.version += 1
        await revoke_sessions(db, actor.id)
        response.delete_cookie("coffeeup_session", path="/")
        audit(db, actor, "PASSWORD_CHANGED", actor)
    return {"ok": True}
