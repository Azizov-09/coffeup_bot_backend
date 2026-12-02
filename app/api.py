"""Typed HTTP contract. Domain dispatch is shared with the bot, never hidden in handlers."""
import inspect
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.core.security import principal, roles
from app.db.models import User
from app.db.session import database
from app.modules import schemas as s

router = APIRouter(prefix="/api/v1")
ERRORS: dict[int | str, dict[str, Any]] = {code: {"model": s.Error} for code in (400, 401, 403, 404, 409, 413, 415, 422, 429, 503)}


def register(method: str, path: str, operation: str, response: Any, body: Any = None,
             allowed: tuple[str, ...] = ("ADMIN",), public: bool = False, upload: bool = False,
             paged: bool = False, binary: bool = False, idempotent: bool = False) -> None:
    async def endpoint(**kwargs: Any) -> Any:
        from app.modules.dispatch import execute
        if not public:
            roles(kwargs["actor"], *allowed)
        elif operation in {"products.get", "products.image_file"} and kwargs["request"].cookies.get("coffeeup_session"):
            try:
                kwargs["actor"] = await principal(kwargs["request"], kwargs["db"])
            except DomainError:
                pass
        return await execute(operation, **kwargs)

    parameters = [inspect.Parameter("request", inspect.Parameter.KEYWORD_ONLY, annotation=Request),
                  inspect.Parameter("response", inspect.Parameter.KEYWORD_ONLY, annotation=Response),
                  inspect.Parameter("db", inspect.Parameter.KEYWORD_ONLY, annotation=AsyncSession, default=Depends(database, scope="function"))]
    if not public:
        parameters.append(inspect.Parameter("actor", inspect.Parameter.KEYWORD_ONLY, annotation=User, default=Depends(principal)))
    for name in ("id", "branch_id"):
        if "{" + name + "}" in path:
            parameters.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=str))
    if body:
        parameters.append(inspect.Parameter("body", inspect.Parameter.KEYWORD_ONLY, annotation=body))
    if upload:
        parameters.append(inspect.Parameter("file", inspect.Parameter.KEYWORD_ONLY, annotation=UploadFile, default=File(description="JPEG/PNG/PDF, max 8 MiB; QR/product accepts images only")))
        if operation != "payments.upload":
            parameters.append(inspect.Parameter("version", inspect.Parameter.KEYWORD_ONLY, annotation=int, default=Query(ge=1)))
    if operation == "geo.nearest":
        parameters.extend([
            inspect.Parameter("latitude", inspect.Parameter.KEYWORD_ONLY, annotation=float, default=Query(ge=-90, le=90, allow_inf_nan=False)),
            inspect.Parameter("longitude", inspect.Parameter.KEYWORD_ONLY, annotation=float, default=Query(ge=-180, le=180, allow_inf_nan=False)),
        ])
    if idempotent:
        parameters.append(inspect.Parameter("idempotency_key", inspect.Parameter.KEYWORD_ONLY, annotation=str, default=Header(alias="Idempotency-Key", min_length=8, max_length=100)))
    if paged:
        for name, annotation, default in [
            ("page", int, Query(1, ge=1)), ("page_size", int, Query(25, ge=1, le=100)),
            ("search", str | None, Query(None, max_length=120)),
            ("sort", Literal["created_at", "-created_at", "name", "-name"], Query("-created_at")),
            ("branch_id", str | None, Query(None)),
            ("status", str | None, Query(None, max_length=24)),
            ("date_from", date | None, Query(None)), ("date_to", date | None, Query(None)),
        ]:
            parameters.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=annotation, default=default))
    endpoint.__name__ = operation.replace(".", "_")
    endpoint.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]
    responses = dict(ERRORS)
    if binary:
        media_types = ["text/csv"] if operation == "reports.export" else ["application/pdf", "image/jpeg", "image/png"] if operation == "payments.file" else ["image/jpeg", "image/png"]
        responses[200] = {"description": "File download", "content": {mime: {"schema": {"type": "string", "format": "binary"}} for mime in media_types}}
    extra = {"x-roles": list(allowed), "x-csrf-required": method != "GET" and (not public or operation == "auth.login")}
    if operation == "auth.login":
        extra["security"] = [{"CSRFToken": []}]
    router.add_api_route(path, endpoint, methods=[method], response_model=None if binary else response,
                         response_class=Response if binary else JSONResponse,
                         operation_id=endpoint.__name__, tags=[operation.split(".")[0]], responses=responses,
                         description=("Public catalog." if public else "Allowed roles: " + ", ".join(allowed) + ". Branch and object ownership restrictions apply. State-changing requests require X-CSRF-Token."),
                         openapi_extra=extra)


register("GET", "/auth/csrf", "auth.csrf", s.CSRF, public=True)
register("POST", "/auth/login", "auth.login", s.UserOut, s.Login, public=True)
register("GET", "/auth/me", "auth.me", s.UserOut, allowed=("CUSTOMER", "ADMIN", "OPERATOR", "BARISTA", "WAITER"))
register("POST", "/auth/logout", "auth.logout", s.OK, allowed=("CUSTOMER", "ADMIN", "OPERATOR", "BARISTA", "WAITER"))
register("POST", "/auth/change-password", "auth.password", s.OK, s.PasswordChange, allowed=("CUSTOMER", "ADMIN", "OPERATOR", "BARISTA", "WAITER"))

for path, name, incoming, patch, outgoing in [
    ("categories", "categories", s.CategoryIn, s.CategoryPatch, s.CategoryOut),
    ("products", "products", s.ProductIn, s.ProductPatch, s.ProductOut),
    ("product-options", "options", s.OptionIn, s.OptionPatch, s.OptionOut),
    ("branches", "branches", s.BranchIn, s.BranchPatch, s.BranchOut),
    ("promo-codes", "promos", s.PromoIn, s.PromoPatch, s.PromoOut),
]:
    register("GET", "/" + path, name + ".list", s.Page.__class_getitem__(outgoing), public=name != "promos", paged=True)
    if name in {"products", "branches"}:
        register("GET", "/" + path + "/{id}", name + ".get", outgoing, public=True)
    register("POST", "/" + path, name + ".create", outgoing, incoming)
    register("PATCH", "/" + path + "/{id}", name + ".update", outgoing, patch)
    register("DELETE", "/" + path + "/{id}", name + ".archive", s.OK, s.Version)

register("POST", "/products/{id}/image", "products.image", s.ProductOut, upload=True)
register("GET", "/products/{id}/image", "products.image_file", None, public=True, binary=True)
register("PUT", "/products/{id}/availability/{branch_id}", "products.availability", s.OK, s.AvailabilityIn)
register("GET", "/geo/nearest", "geo.nearest", list[s.NearbyBranch], public=True)

customer_roles = ("CUSTOMER", "ADMIN", "OPERATOR", "WAITER")
staff = ("ADMIN", "OPERATOR", "BARISTA", "WAITER")
order_staff = ("ADMIN", "OPERATOR", "WAITER")
kitchen = ("ADMIN", "OPERATOR", "BARISTA")
finance = ("ADMIN", "OPERATOR")
register("GET", "/cart", "cart.get", s.CartOut, allowed=customer_roles)
register("POST", "/cart/items", "cart.add", s.CartOut, s.CartItemIn, allowed=customer_roles)
register("PATCH", "/cart/items/{id}", "cart.update", s.CartOut, s.CartItemPatch, allowed=customer_roles)
register("DELETE", "/cart/items/{id}", "cart.remove", s.CartOut, s.Version, allowed=customer_roles)
register("GET", "/addresses", "addresses.list", list[s.AddressOut], allowed=customer_roles)
register("POST", "/addresses", "addresses.create", s.AddressOut, s.AddressIn, allowed=customer_roles)
register("DELETE", "/addresses/{id}", "addresses.remove", s.OK, s.Version, allowed=customer_roles)
register("POST", "/orders/quote", "orders.quote", s.Quote, s.Checkout, allowed=customer_roles)
register("POST", "/orders", "orders.create", s.OrderOut, s.Checkout, allowed=customer_roles, idempotent=True)
register("GET", "/orders", "orders.list", s.Page[s.OrderOut], allowed=(*staff, "CUSTOMER"), paged=True)
register("GET", "/orders/{id}", "orders.get", s.OrderOut, allowed=(*staff, "CUSTOMER"))
register("PATCH", "/orders/{id}", "orders.update", s.OrderOut, s.OrderPatch, allowed=finance)
for action in ("accept", "start-preparation", "mark-ready", "dispatch", "complete", "cancel"):
    register("POST", "/orders/{id}/" + action, "orders." + action, s.OrderOut, s.Action, allowed=kitchen if action in {"start-preparation", "mark-ready"} else (*order_staff, "CUSTOMER") if action == "cancel" else order_staff)
register("GET", "/orders/{id}/history", "orders.history", list[s.HistoryOut], allowed=(*staff, "CUSTOMER"))
register("POST", "/orders/{id}/repeat", "orders.repeat", s.CartOut, allowed=customer_roles)

register("GET", "/payments", "payments.list", s.Page[s.PaymentOut], allowed=finance, paged=True)
register("GET", "/payments/{id}", "payments.get", s.PaymentOut, allowed=(*finance, "CUSTOMER"))
register("GET", "/payments/{id}/receipts", "payments.receipts", list[s.ReceiptOut], allowed=(*finance, "CUSTOMER"))
register("POST", "/payments/{id}/receipts", "payments.upload", s.ReceiptOut, allowed=(*finance, "CUSTOMER"), upload=True)
register("GET", "/receipts/{id}/file", "payments.file", None, allowed=(*finance, "CUSTOMER"), binary=True)
for action in ("approve", "reject", "confirm-cash", "refund"):
    register("POST", "/payments/{id}/" + action, "payments." + action, s.PaymentOut, s.PaymentAction, allowed=finance, idempotent=True)
register("GET", "/payment-settings", "payment_settings.list", list[s.PaymentSettingOut])
register("PATCH", "/payment-settings/{id}", "payment_settings.update", s.PaymentSettingOut, s.PaymentSettingPatch)
register("POST", "/payment-settings/{id}/qr", "payment_settings.qr", s.PaymentSettingOut, upload=True)
register("GET", "/payment-settings/{id}/qr-file", "payment_settings.qr_file", None, binary=True)
register("GET", "/payments/{id}/qr", "payments.qr_file", None, allowed=(*finance, "CUSTOMER"), binary=True)

register("GET", "/customers", "customers.list", s.Page[s.UserOut], allowed=order_staff, paged=True)
register("GET", "/customers/{id}", "customers.get", s.UserOut, allowed=order_staff)
register("PATCH", "/customers/{id}", "customers.update", s.UserOut, s.CustomerPatch, allowed=finance)
register("GET", "/customers/{id}/orders", "customers.orders", s.Page[s.OrderOut], allowed=order_staff, paged=True)
register("GET", "/customers/{id}/bonus-transactions", "customers.bonuses", s.Page[s.BonusOut], paged=True)
register("GET", "/employees", "employees.list", s.Page[s.UserOut], paged=True)
register("POST", "/employees", "employees.create", s.UserOut, s.EmployeeCreate)
register("PATCH", "/employees/{id}", "employees.update", s.UserOut, s.EmployeePatch)
register("POST", "/employees/{id}/deactivate", "employees.deactivate", s.OK, s.Version)

register("GET", "/bonus-transactions", "bonuses.list", s.Page[s.BonusOut], paged=True)
register("GET", "/referrals", "referrals.list", s.Page[s.ReferralOut], paged=True)
register("GET", "/campaigns", "campaigns.list", s.Page[s.CampaignOut], paged=True)
register("POST", "/campaigns", "campaigns.create", s.CampaignOut, s.CampaignIn)
register("POST", "/campaigns/{id}/send", "campaigns.send", s.CampaignOut, s.Version)
register("GET", "/reviews", "reviews.list", s.Page[s.ReviewOut], paged=True)
register("POST", "/reviews", "reviews.create", s.ReviewOut, s.ReviewIn, allowed=("CUSTOMER",))
register("GET", "/favorites", "favorites.list", list[s.ProductOut], allowed=("CUSTOMER",))
register("PUT", "/favorites/{id}", "favorites.add", s.OK, allowed=("CUSTOMER",))
register("DELETE", "/favorites/{id}", "favorites.remove", s.OK, allowed=("CUSTOMER",))
register("GET", "/support", "support.list", s.Page[s.SupportOut], allowed=(*finance, "CUSTOMER"), paged=True)
register("POST", "/support", "support.create", s.SupportOut, s.SupportIn, allowed=("CUSTOMER",))
register("GET", "/support/{id}", "support.get", s.SupportOut, allowed=(*finance, "CUSTOMER"))
register("POST", "/support/{id}/reply", "support.reply", s.SupportOut, s.Reply, allowed=finance)
register("POST", "/support/{id}/close", "support.close", s.SupportOut, s.Version, allowed=finance)
for path in ("summary", "revenue", "products", "branches", "export"):
    register("GET", "/reports/" + path, "reports." + path, s.Summary if path == "summary" else list[s.Metric], paged=True, binary=path == "export")
register("GET", "/dashboard/summary", "reports.dashboard", s.Summary, allowed=finance, paged=True)
register("GET", "/settings", "settings.get", s.SettingsOut)
register("PATCH", "/settings", "settings.update", s.SettingsOut, s.SettingsPatch)
register("GET", "/audit-logs", "audit.list", s.Page[s.AuditOut], paged=True)
