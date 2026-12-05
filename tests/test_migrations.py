import os
import secrets
import subprocess
import sys

from sqlalchemy import MetaData, Table, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.db import models as m


async def test_fresh_postgresql_upgrade_downgrade_upgrade():
    url = make_url(settings().database_url)
    assert url.database.endswith("_test")
    database = "coffeeup_migration_"+secrets.token_hex(6)+"_test"
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.exec_driver_sql('CREATE DATABASE "'+database+'"')
    try:
        target = url.set(database=database).render_as_string(hide_password=False)
        env = {**os.environ, "DATABASE_URL": target, "MIGRATION_DATABASE_URL": target}
        for args in (["upgrade", "head"], ["check"], ["downgrade", "base"], ["upgrade", "head"], ["check"]):
            result = subprocess.run([sys.executable, "-m", "alembic", *args], env=env, capture_output=True, text=True)
            assert result.returncode == 0, result.stdout+result.stderr
        engine = create_async_engine(target)
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM users")) == 0
            assert await connection.scalar(text("SELECT count(*) FROM payment_settings WHERE active")) == 0
        # Upgrade a real old-format order without rewriting any financial data.
        result = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "20261201_seeders"], env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout+result.stderr
        async with engine.begin() as connection:
            customer_id, branch_id, order_id = m.uid(), m.uid(), m.uid()
            await connection.execute(m.User.__table__.insert().values(id=customer_id, name="Synthetic legacy customer"))
            admin_id = m.uid()
            await connection.execute(m.User.__table__.insert().values(id=admin_id, name="Migration admin", login="migration_admin", role="ADMIN", telegram_id=5098008350))
            await connection.execute(text("UPDATE system_settings SET version=17, bonus_percent=5, referral_reward=6000 WHERE id='global'"))
            old_settings = await connection.scalar(text("SELECT to_jsonb(s) FROM system_settings s WHERE id='global'"))
            await connection.execute(m.Branch.__table__.insert().values(id=branch_id, name="Legacy branch", address="Test", latitude=41, longitude=69))
            legacy = await connection.run_sync(lambda sync: Table("orders", MetaData(), autoload_with=sync))
            await connection.execute(legacy.insert().values(id=order_id, created_at=m.now(), version=1, number="LEGACY-MIGRATION", customer_id=customer_id, branch_id=branch_id, status="COMPLETED", fulfillment="DELIVERY", subtotal=25000, delivery_fee=7000, discount=2000, bonus_spent=1000, total=29000, notes="Synthetic historical snapshot", estimated_minutes=15, idempotency_key="legacy-migration", request_hash="0"*64))
            await connection.execute(m.Payment.__table__.insert().values(order_id=order_id, method="CASH", status="PAID", amount=29000))
            old_order = await connection.scalar(text("SELECT to_jsonb(o) FROM orders o"))
            old_payment = await connection.scalar(text("SELECT to_jsonb(p) FROM payments p"))
        result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout+result.stderr
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT to_jsonb(o) - 'order_surcharge' FROM orders o")) == old_order
            assert await connection.scalar(text("SELECT order_surcharge FROM orders")) == 0
            assert await connection.scalar(text("SELECT to_jsonb(p) FROM payments p")) == old_payment
            assert await connection.scalar(text("SELECT to_jsonb(s) - 'contact_phone' FROM system_settings s WHERE id='global'")) == old_settings
            assert await connection.scalar(text("SELECT contact_phone FROM system_settings WHERE id='global'")) == "+998990824411"
            assert await connection.scalar(text("SELECT telegram_id FROM users WHERE id=:id"), {"id": admin_id}) == 5098008350
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE system_settings SET contact_phone='+998901234567' WHERE id='global'"))
        result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout+result.stderr
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT contact_phone FROM system_settings WHERE id='global'")) == "+998901234567"
        await engine.dispose()
    finally:
        async with admin.connect() as connection:
            await connection.exec_driver_sql('DROP DATABASE "'+database+'" WITH (FORCE)')
        await admin.dispose()
