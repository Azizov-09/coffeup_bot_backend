"""Real PostgreSQL only. Destructive fixtures require a distinct local *_test database."""
import os
import secrets
import subprocess
import sys

import httpx
import pytest
from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

values = dotenv_values(".env")
TEST_PASSWORD = secrets.token_urlsafe(24)
test_url = os.environ.get("TEST_DATABASE_URL") or values.get("TEST_DATABASE_URL", "")
parsed = make_url(test_url)
if not (parsed.database and parsed.database.endswith("_test") and parsed.host in {"127.0.0.1", "localhost", "db"}):
    raise RuntimeError("Tests require an explicitly configured local *_test PostgreSQL database")
if test_url == (os.environ.get("DATABASE_URL") or values.get("DATABASE_URL")):
    raise RuntimeError("Test database must differ from development database")
os.environ["DATABASE_URL"] = test_url
os.environ["MIGRATION_DATABASE_URL"] = test_url
os.environ["ENVIRONMENT"] = "test"
os.environ["BOT_TOKEN"] = ""
os.environ["STORAGE_PATH"] = ".cache/test-private"
subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)

from app.core.security import passwords  # noqa: E402
from app.db import models as m  # noqa: E402
from app.db.session import database  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
async def factory():
    engine = create_async_engine(test_url, poolclass=NullPool, hide_parameters=True)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    async with engine.connect() as guard:
        await guard.execute(text("SELECT pg_advisory_lock(76001999)"))
        await guard.commit()
        try:
            async with engine.begin() as connection:
                names = ", ".join('"' + name + '"' for name in m.Base.metadata.tables)
                await connection.execute(text("TRUNCATE TABLE " + names + " RESTART IDENTITY CASCADE"))
            async def override():
                async with factory.begin() as db:
                    yield db
            app.dependency_overrides[database] = override
            yield factory
        finally:
            app.dependency_overrides.clear()
            await guard.execute(text("SELECT pg_advisory_unlock(76001999)"))
            await guard.commit()
    await engine.dispose()


@pytest.fixture
async def seed(factory):
    async with factory.begin() as db:
        b = m.Branch(name="Test A", address="Test", latitude=41.31, longitude=69.28, opens_at="00:00", closes_at="00:00")
        other = m.Branch(name="Test B", address="Test", latitude=41.4, longitude=69.4, opens_at="00:00", closes_at="00:00")
        db.add_all([b, other])
        category = m.Category(name="Kofe")
        db.add(category)
        await db.flush()
        product = m.Product(category_id=category.id, name="Latte")
        db.add(product)
        users = {}
        for login, role in [("admin", "ADMIN"), ("operator", "OPERATOR"), ("barista", "BARISTA"), ("outsider", "OPERATOR"), ("customer", "CUSTOMER"), ("customer2", "CUSTOMER")]:
            user = m.User(name=login, login=login, role=role, password_hash=passwords.hash(TEST_PASSWORD))
            db.add(user)
            users[login] = user
        await db.flush()
        db.add(m.Variant(product_id=product.id, size="M", price=25000))
        db.add(m.Assignment(user_id=users["operator"].id, branch_id=b.id))
        db.add(m.Assignment(user_id=users["barista"].id, branch_id=b.id))
        db.add(m.Assignment(user_id=users["outsider"].id, branch_id=other.id))
        db.add(m.SystemSetting(id="global"))
        for method in ("CASH", "CARD_TRANSFER", "QR_TRANSFER"):
            db.add(m.PaymentSetting(method=method))
        return {"branch": b.id, "other_branch": other.id, "product": product.id, "category": category.id, **{k: v.id for k, v in users.items()}}


@pytest.fixture
async def client(factory):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def login(client, username):
    csrf = (await client.get("/api/v1/auth/csrf")).json()["csrf_token"]
    response = await client.post("/api/v1/auth/login", json={"login": username, "password": TEST_PASSWORD}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.text
    csrf = (await client.get("/api/v1/auth/csrf")).json()["csrf_token"]
    client.headers["X-CSRF-Token"] = csrf
    return response


def checkout_data(seed, method="CASH", fulfillment="PICKUP"):
    body = {"branch_id": seed["branch"], "fulfillment": fulfillment, "payment_method": method, "items": [{"product_id": seed["product"], "size": "M", "temperature": "HOT", "sugar": 0, "quantity": 1}]}
    if fulfillment == "DELIVERY":
        body["address"] = {"address": "Test address", "latitude": 41.31, "longitude": 69.28}
    return body


async def create_order(client, seed, method="CASH", fulfillment="PICKUP", key="checkout-0001"):
    body = checkout_data(seed, method, fulfillment)
    quoted = await client.post("/api/v1/orders/quote", json=body)
    assert quoted.status_code == 200, quoted.text
    body["expected_total"] = quoted.json()["total"]
    response = await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": key})
    assert response.status_code == 200, response.text
    return response.json()
