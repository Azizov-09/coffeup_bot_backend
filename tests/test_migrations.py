import os
import secrets
import subprocess
import sys

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings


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
        await engine.dispose()
    finally:
        async with admin.connect() as connection:
            await connection.exec_driver_sql('DROP DATABASE "'+database+'" WITH (FORCE)')
        await admin.dispose()
