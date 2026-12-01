import json
from pathlib import Path

from fastapi.openapi.models import OpenAPI

from app.main import app


def test_published_contract_matches_application():
    published = json.loads(Path("openapi.json").read_text(encoding="utf-8"))
    OpenAPI.model_validate(published)
    assert published == app.openapi()
    assert published["info"]["version"] == "1.0.0"
    expected = {
        "/health": "get", "/ready": "get", "/api/v1/auth/csrf": "get", "/api/v1/auth/login": "post",
        "/api/v1/auth/me": "get", "/api/v1/auth/logout": "post", "/api/v1/auth/change-password": "post",
        "/api/v1/dashboard/summary": "get", "/api/v1/orders": "get post", "/api/v1/orders/{id}": "get patch",
        "/api/v1/orders/{id}/history": "get", "/api/v1/payments": "get", "/api/v1/payments/{id}": "get",
        "/api/v1/payments/{id}/receipts": "get", "/api/v1/receipts/{id}/file": "get",
        "/api/v1/payment-settings": "get", "/api/v1/payment-settings/{id}": "patch",
        "/api/v1/payment-settings/{id}/qr": "post", "/api/v1/customers": "get", "/api/v1/customers/{id}": "get patch",
        "/api/v1/customers/{id}/orders": "get", "/api/v1/customers/{id}/bonus-transactions": "get",
        "/api/v1/employees": "get post", "/api/v1/employees/{id}": "patch", "/api/v1/employees/{id}/deactivate": "post",
        "/api/v1/bonus-transactions": "get", "/api/v1/referrals": "get", "/api/v1/campaigns": "get post",
        "/api/v1/campaigns/{id}/send": "post", "/api/v1/reviews": "get", "/api/v1/support": "get",
        "/api/v1/support/{id}": "get", "/api/v1/support/{id}/reply": "post", "/api/v1/support/{id}/close": "post",
        "/api/v1/settings": "get patch", "/api/v1/audit-logs": "get",
    }
    for resource in ("categories", "products", "product-options", "branches", "promo-codes"):
        expected["/api/v1/"+resource] = "get post"
        expected["/api/v1/"+resource+"/{id}"] = "patch delete" + (" get" if resource in {"products", "branches"} else "")
    for action in ("accept", "start-preparation", "mark-ready", "dispatch", "complete", "cancel"):
        expected["/api/v1/orders/{id}/"+action] = "post"
    for action in ("approve", "reject", "confirm-cash", "refund"):
        expected["/api/v1/payments/{id}/"+action] = "post"
    for kind in ("summary", "revenue", "products", "branches", "export"):
        expected["/api/v1/reports/"+kind] = "get"
    expected["/api/v1/products/{id}/image"] = "post"
    for path, methods in expected.items():
        assert set(methods.split()) <= set(published["paths"][path]), path
    ids = [op["operationId"] for methods in published["paths"].values() for op in methods.values() if isinstance(op, dict) and "operationId" in op]
    assert len(ids) == len(set(ids))
