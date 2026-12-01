import asyncio
import json
import secrets
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select

from app import seeders
from app.core.errors import DomainError
from app.core.security import passwords
from app.db import models as m
from tests.conftest import TEST_PASSWORD, checkout_data, login
from tests.test_orders import create_order


@pytest.fixture
def seed_path():
    # Windows Python's 0700 temp directories exclude the restricted test token.
    root = Path(".cache").resolve()
    target = root / ("seed-test-"+secrets.token_hex(8))
    target.mkdir(parents=True)
    yield target
    assert target.resolve().is_relative_to(root) and target.resolve() != root
    shutil.rmtree(target)


async def test_database_seeders_are_repeatable_and_preserve_edits(factory, seed_path, monkeypatch):
    monkeypatch.setattr(seeders, "settings", lambda: SimpleNamespace(environment="development"))
    monkeypatch.setattr(seeders, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True))
    output = seed_path / "credentials" / "accounts.json"
    await seeders.run(factory=factory, credentials_path=output)
    credentials_text = output.read_text(encoding="utf-8")
    accounts = json.loads(credentials_text)["accounts"]
    assert len(accounts) == 6 and all(len(a["password"]) >= 24 for a in accounts)
    async with factory.begin() as db:
        assert set(await db.scalars(select(m.User.role))) == {"ADMIN", "WAITER", "OPERATOR", "BARISTA", "CUSTOMER"}
        assert set(await db.scalars(select(m.Order.status))) == {"NEW", "ACCEPTED", "PREPARING", "READY", "COMPLETED", "CANCELLED"}
        assert await db.scalar(select(func.count()).select_from(m.Notification)) == 0
        assert await db.scalar(select(func.count()).select_from(m.Payment).where(m.Payment.status == "PAID")) == 2
        assert await db.scalar(select(func.count()).select_from(m.Review)) == 1
        assert await db.scalar(select(func.count()).select_from(m.BonusTransaction)) == 1
        assert all(tg is None for tg in await db.scalars(select(m.User.telegram_id)))
        latte_id = (await db.get(m.SeedRecord, "product:latte")).resource_id
        product = await db.get(m.Product, latte_id)
        product.name = "Latte — admin tahriri"
        operator = await db.scalar(select(m.User).where(m.User.login == "demo_operator"))
        changed_hash = passwords.hash(secrets.token_urlsafe(24))
        operator.password_hash = changed_hash
        waiter = await db.scalar(select(m.User).where(m.User.login == "demo_waiter"))
        waiter.active = False
        await db.execute(delete(m.Assignment).where(m.Assignment.user_id == waiter.id))
        await db.flush()
        counts = {table: await db.scalar(select(func.count()).select_from(model)) for table, model in [("users", m.User), ("products", m.Product), ("orders", m.Order), ("history", m.OrderHistory), ("bonus", m.BonusTransaction), ("assignments", m.Assignment)]}
    await asyncio.gather(*(seeders.run(factory=factory, credentials_path=output) for _ in range(2)))
    assert output.read_text(encoding="utf-8") == credentials_text
    async with factory() as db:
        assert (await db.get(m.Product, latte_id)).name == "Latte — admin tahriri"
        assert (await db.scalar(select(m.User).where(m.User.login == "demo_operator"))).password_hash == changed_hash
        waiter = await db.scalar(select(m.User).where(m.User.login == "demo_waiter"))
        assert not waiter.active
        assert await db.scalar(select(func.count()).select_from(m.Assignment).where(m.Assignment.user_id == waiter.id)) == 0
        for table, model in [("users", m.User), ("products", m.Product), ("orders", m.Order), ("history", m.OrderHistory), ("bonus", m.BonusTransaction), ("assignments", m.Assignment)]:
            assert await db.scalar(select(func.count()).select_from(model)) == counts[table]


async def test_seeding_refuses_production_before_writing(factory, seed_path, monkeypatch):
    monkeypatch.setattr(seeders, "settings", lambda: SimpleNamespace(environment="production"))
    output = seed_path / "forbidden" / "accounts.json"
    with pytest.raises(DomainError, match="development"):
        await seeders.run(factory=factory, credentials_path=output)
    assert not output.parent.exists()


async def test_seed_login_collision_rolls_back_without_changing_account(factory, seed_path, monkeypatch):
    monkeypatch.setattr(seeders, "settings", lambda: SimpleNamespace(environment="development"))
    monkeypatch.setattr(seeders, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True))
    async with factory.begin() as db:
        user = m.User(login="demo_waiter", name="Existing account", role="CUSTOMER")
        db.add(user)
        await db.flush()
        user_id = user.id
    with pytest.raises(DomainError):
        await seeders.run(factory=factory, credentials_path=seed_path / "collision" / "accounts.json")
    async with factory() as db:
        assert (await db.get(m.User, user_id)).role == "CUSTOMER"
        assert await db.scalar(select(func.count()).select_from(m.SeedRecord)) == 0
        assert await db.scalar(select(m.User.id).where(m.User.login == "demo_admin")) is None


async def test_waiter_branch_scope_and_finance_denials(client, seed, factory):
    async with factory.begin() as db:
        user = m.User(login="waiter", name="Ofitsiant", role="WAITER", password_hash=passwords.hash(TEST_PASSWORD))
        db.add(user)
        await db.flush()
        db.add(m.Assignment(user_id=user.id, branch_id=seed["branch"]))
    await login(client, "customer")
    own = await create_order(client, seed)
    foreign_body = checkout_data(seed)
    foreign_body["branch_id"] = seed["other_branch"]
    foreign_body["expected_total"] = (await client.post("/api/v1/orders/quote", json=foreign_body)).json()["total"]
    foreign = await client.post("/api/v1/orders", json=foreign_body, headers={"Idempotency-Key": "waiter-other-branch"})
    assert foreign.status_code == 200, foreign.text
    await login(client, "waiter")
    assert (await client.get("/api/v1/auth/me")).json()["role"] == "WAITER"
    assert (await client.get("/api/v1/orders")).json()["total"] == 1
    assert (await client.get("/api/v1/orders/"+foreign.json()["id"])).status_code == 403
    assert (await client.get("/api/v1/orders", params={"branch_id": seed["other_branch"]})).status_code == 403
    for route in ("payments", "employees", "reports/summary", "payment-settings", "dashboard/summary"):
        assert (await client.get("/api/v1/"+route)).status_code == 403
    assert (await client.post(f"/api/v1/payments/{own['payment_id']}/confirm-cash", json={"version": 1, "amount": own["total"]}, headers={"Idempotency-Key": "waiter-denied-cash"})).status_code == 403
    assert (await client.post(f"/api/v1/orders/{own['id']}/start-preparation", json={"version": own["version"]})).status_code == 403
    accepted = await client.post(f"/api/v1/orders/{own['id']}/accept", json={"version": own["version"]})
    assert accepted.status_code == 200 and accepted.json()["status"] == "ACCEPTED"
    body = checkout_data(seed)
    body["customer_id"] = seed["customer2"]
    body["expected_total"] = (await client.post("/api/v1/orders/quote", json=body)).json()["total"]
    created = await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": "waiter-own-customer"})
    assert created.status_code == 200, created.text
    body["branch_id"] = seed["other_branch"]
    assert (await client.post("/api/v1/orders", json=body, headers={"Idempotency-Key": "waiter-denied-customer"})).status_code == 403
