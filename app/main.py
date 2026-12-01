from contextlib import asynccontextmanager

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api import router
from app.core.config import settings
from app.core.errors import DomainError
from app.core.middleware import BodyLimitMiddleware
from app.db.session import SessionFactory, engine
from app.modules.schemas import Error, Health


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(title="COFFEEUP.UZ API", version="1.1.0", lifespan=lifespan,
              description="Integer UZS. UTC timestamps. Same-origin HttpOnly sessions. Manual payment verification only.")
app.add_middleware(CORSMiddleware, allow_origins=settings().allowed_origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PATCH", "DELETE", "PUT"],
                   allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key"])
app.add_middleware(BodyLimitMiddleware)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    if settings().cookie_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@app.exception_handler(DomainError)
async def domain_error(request: Request, exc: DomainError):
    return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message, "details": exc.details})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": "Kiritilgan ma’lumotlarni tekshiring", "details": {"fields": [{"location": list(e["loc"]), "type": e["type"]} for e in exc.errors()]}})


@app.exception_handler(IntegrityError)
async def integrity_error(request: Request, exc: IntegrityError):
    return JSONResponse(status_code=409, content={"code": "INTEGRITY_CONFLICT", "message": "Takroriy yoki bog‘liq ma’lumot mavjud", "details": {}})


@app.get("/health", response_model=Health)
async def health():
    return {"status": "ok"}


@app.get("/ready", response_model=Health, responses={503: {"model": Error}})
async def ready():
    try:
        async with SessionFactory() as db:
            revision = await db.scalar(text("SELECT version_num FROM alembic_version"))
            if revision != ScriptDirectory.from_config(Config("alembic.ini")).get_current_head():
                raise RuntimeError("Migrations are not current")
        return {"status": "ready"}
    except Exception:
        raise DomainError("NOT_READY", "Ma’lumotlar bazasi tayyor emas", 503) from None


app.include_router(router)
_original_openapi = app.openapi


def contract():
    schema = _original_openapi()
    schema["components"].setdefault("securitySchemes", {}).update({
        "SessionCookie": {"type": "apiKey", "in": "cookie", "name": "coffeeup_session"},
        "CSRFToken": {"type": "apiKey", "in": "header", "name": "X-CSRF-Token"},
    })
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            if not isinstance(operation, dict) or "operationId" not in operation:
                continue
            if path.startswith("/api/v1/") and not (path.startswith("/api/v1/auth/") and path.endswith(("csrf", "login"))):
                if operation.get("description", "").startswith("Public"):
                    continue
                operation["security"] = [{"SessionCookie": [], **({"CSRFToken": []} if method != "get" else {})}]
    return schema


app.openapi = contract  # type: ignore[method-assign]
