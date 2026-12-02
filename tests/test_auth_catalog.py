import secrets

from sqlalchemy import select

from app.db import models as m
from tests.conftest import TEST_PASSWORD, create_order, login


async def test_sessions_csrf_revocation_and_errors(client, seed):
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await client.post("/api/v1/auth/login", json={"login": "admin", "password": TEST_PASSWORD})).status_code == 403
    await login(client, "admin")
    cookie = client.cookies.get("coffeeup_session")
    assert cookie
    request = await client.post("/api/v1/categories", json={"name": "Missing CSRF"}, headers={"X-CSRF-Token": ""})
    assert request.status_code == 403
    response = await client.post("/api/v1/auth/change-password", json={"current_password": TEST_PASSWORD, "new_password": secrets.token_urlsafe(24)})
    assert response.status_code == 200, response.text
    client.cookies.set("coffeeup_session", cookie)
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_login_rate_limit_persists_failed_requests(client, seed):
    for attempt in range(6):
        csrf = (await client.get("/api/v1/auth/csrf")).json()["csrf_token"]
        response = await client.post("/api/v1/auth/login", json={"login": "admin", "password": "wrong"}, headers={"X-CSRF-Token": csrf})
        assert response.status_code == (401 if attempt < 5 else 429), response.text


async def test_catalog_crud_archive_and_versions(client, seed):
    await login(client, "admin")
    category = (await client.post("/api/v1/categories", json={"name": "Tea"})).json()
    payload = {"category_id": category["id"], "name": "Tea", "variants": [{"size": "S", "price": 12000}]}
    response = await client.post("/api/v1/products", json=payload)
    assert response.status_code == 200, response.text
    product = response.json()
    payload.update(version=product["version"], name="Updated Tea")
    updated = await client.patch(f"/api/v1/products/{product['id']}", json=payload)
    assert updated.status_code == 200, updated.text
    assert (await client.patch(f"/api/v1/products/{product['id']}", json=payload)).status_code == 409
    assert (await client.request("DELETE", f"/api/v1/products/{product['id']}", json={"version": updated.json()["version"]})).status_code == 200
    archived = await client.get(f"/api/v1/products/{product['id']}")
    assert archived.status_code == 200 and archived.json()["active"] is False
    await login(client, "customer")
    assert (await client.get(f"/api/v1/products/{product['id']}")).status_code == 404


async def test_all_admin_read_endpoints_and_employee_lifecycle(client, seed):
    await login(client, "admin")
    for path in ["categories", "products", "product-options", "branches", "promo-codes", "customers", "employees", "orders", "payments", "payment-settings", "bonus-transactions", "referrals", "campaigns", "reviews", "support", "settings", "audit-logs", "reports/summary", "reports/revenue", "reports/products", "reports/branches", "reports/export", "dashboard/summary"]:
        response = await client.get("/api/v1/"+path)
        assert response.status_code == 200, (path, response.text)
    employee = await client.post("/api/v1/employees", json={"login": "newoperator", "password": secrets.token_urlsafe(24), "name": "New operator", "role": "OPERATOR", "branch_ids": [seed["branch"]]})
    assert employee.status_code == 200, employee.text
    data = employee.json()
    response = await client.post(f"/api/v1/employees/{data['id']}/deactivate", json={"version": data["version"]})
    assert response.status_code == 200, response.text


async def test_object_ownership_and_branch_customer_scope(client, seed):
    await login(client, "customer")
    order = await create_order(client, seed)
    address = (await client.post("/api/v1/addresses", json={"address": "Private address"})).json()
    await login(client, "customer2")
    assert (await client.get(f"/api/v1/orders/{order['id']}")).status_code == 403
    assert (await client.request("DELETE", f"/api/v1/addresses/{address['id']}", json={"version": address["version"]})).status_code == 403
    await login(client, "outsider")
    assert (await client.get(f"/api/v1/customers/{seed['customer']}")).status_code == 403
    assert (await client.get("/api/v1/customers")).json()["total"] == 0


async def test_expired_session_and_deactivated_employee(client, seed, factory):
    from datetime import timedelta
    await login(client, "operator")
    async with factory.begin() as db:
        session = await db.scalar(select(m.Session).where(m.Session.user_id == seed["operator"], m.Session.revoked.is_(False)))
        session.expires_at = m.now() - timedelta(seconds=1)
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    await login(client, "operator")
    async with factory.begin() as db:
        user = await db.get(m.User, seed["operator"])
        user.active = False
    assert (await client.get("/api/v1/orders")).status_code == 401
