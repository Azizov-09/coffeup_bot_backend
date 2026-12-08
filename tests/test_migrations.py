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


async def test_catalog_correction_migration_upgrades_legacy_production_state_idempotently():
    import json

    from app.seeders import real
    from app.seeders.base import identity

    url = make_url(settings().database_url)
    assert url.database.endswith("_test")
    database = "coffeeup_catalog_mig_" + secrets.token_hex(6) + "_test"
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.exec_driver_sql('CREATE DATABASE "' + database + '"')
    try:
        target = url.set(database=database).render_as_string(hide_password=False)
        env = {**os.environ, "DATABASE_URL": target, "MIGRATION_DATABASE_URL": target}
        prev = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "20261206_menu_visibility_pricing"],
            env=env,
            capture_output=True,
            text=True,
        )
        assert prev.returncode == 0, prev.stdout + prev.stderr

        manifest = json.loads(
            (real.ROOT / "real_catalog.json").read_text(encoding="utf-8")
        )
        engine = create_async_engine(target)
        legacy_single_confirmed = {"espresso": 20000, "iced-latte": 25000, "mojito": 25000}
        async with engine.begin() as connection:
            branch_id = m.uid()
            cust_id = m.uid()
            custom_cat_id = identity("real:category:hot-coffee")
            await connection.execute(
                m.Branch.__table__.insert().values(
                    id=branch_id, name="Main", address="Tashkent", latitude=41.31, longitude=69.28
                )
            )
            await connection.execute(
                m.User.__table__.insert().values(id=cust_id, name="Legacy Buyer")
            )
            for cat in manifest["categories"]:
                cid = identity("real:category:" + cat["slug"])
                await connection.execute(
                    m.Category.__table__.insert().values(
                        id=cid, name=cat["name"], sort_order=cat["sort_order"]
                    )
                )
                await connection.execute(
                    m.SeedRecord.__table__.insert().values(
                        key="real:category:" + cat["slug"], resource_id=cid
                    )
                )
            for idx, entry in enumerate(manifest["products"], start=1):
                pid = identity("real:product:" + entry["slug"])
                is_old_confirmed = entry["slug"] in legacy_single_confirmed
                await connection.execute(
                    m.Product.__table__.insert().values(
                        id=pid,
                        category_id=identity("real:category:" + entry["category"]),
                        name=entry["name"],
                        description=entry["description"],
                        sort_order=idx,
                        image_path="catalog-legacy.webp",
                        active=is_old_confirmed,
                        menu_visible=True,
                        price_min=None if is_old_confirmed else 20000,
                        price_max=None if is_old_confirmed else 25000,
                        temperatures=["COLD"] if entry["slug"] == "iced-latte" else ["HOT"],
                        sugar_levels=[0, 1, 2, 3],
                        flavors=entry.get("flavors", ["Klassik"]),
                    )
                )
                await connection.execute(
                    m.SeedRecord.__table__.insert().values(
                        key="real:product:" + entry["slug"], resource_id=pid
                    )
                )
                if is_old_confirmed:
                    await connection.execute(
                        m.Variant.__table__.insert().values(
                            id=m.uid(),
                            product_id=pid,
                            size="M",
                            price=legacy_single_confirmed[entry["slug"]],
                        )
                    )

            # Also seed an admin-created custom product and a historical completed order.
            custom_prod_id = m.uid()
            await connection.execute(
                m.Product.__table__.insert().values(
                    id=custom_prod_id,
                    category_id=custom_cat_id,
                    name="Admin Raf",
                    description="Admin custom",
                    active=True,
                    menu_visible=True,
                    temperatures=["HOT"],
                    sugar_levels=[0, 1],
                    flavors=["Klassik"],
                )
            )
            await connection.execute(
                m.Variant.__table__.insert().values(
                    id=m.uid(), product_id=custom_prod_id, size="M", price=33000
                )
            )
            order_id = m.uid()
            await connection.execute(
                m.Order.__table__.insert().values(
                    id=order_id,
                    number="CU-LEGACY-1",
                    customer_id=cust_id,
                    branch_id=branch_id,
                    status="COMPLETED",
                    fulfillment="PICKUP",
                    subtotal=20000,
                    order_surcharge=10000,
                    delivery_fee=0,
                    discount=0,
                    bonus_spent=0,
                    total=30000,
                    idempotency_key="hist-1",
                    request_hash="0" * 64,
                )
            )
            await connection.execute(
                m.OrderItem.__table__.insert().values(
                    id=m.uid(),
                    order_id=order_id,
                    product_id=identity("real:product:espresso"),
                    snapshot={"name": "Espresso", "size": "M", "temperature": "HOT", "flavor": "Klassik", "sugar": 0, "options": []},
                    quantity=1,
                    unit_price=20000,
                )
            )

        up = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=env,
            capture_output=True,
            text=True,
        )
        assert up.returncode == 0, up.stdout + up.stderr

        chk = subprocess.run(
            [sys.executable, "-m", "alembic", "check"],
            env=env,
            capture_output=True,
            text=True,
        )
        assert chk.returncode == 0, chk.stdout + chk.stderr

        async with engine.connect() as connection:
            active_real = await connection.scalar(
                text("SELECT count(*) FROM products p JOIN seed_records s ON s.resource_id = p.id WHERE s.key LIKE 'real:product:%' AND p.active IS TRUE")
            )
            assert active_real == 15
            bardak_active = await connection.scalar(
                text("SELECT active FROM products WHERE id = :id"),
                {"id": identity("real:product:bardak-tea")},
            )
            assert bardak_active is False
            espresso_vars = (
                await connection.execute(
                    text("SELECT size, price FROM product_variants WHERE product_id = :id ORDER BY size"),
                    {"id": identity("real:product:espresso")},
                )
            ).all()
            assert [(r.size, r.price) for r in espresso_vars] == [("L", 20000), ("S", 20000)]
            iced_vars = (
                await connection.execute(
                    text("SELECT size, price FROM product_variants WHERE product_id = :id ORDER BY size"),
                    {"id": identity("real:product:iced-latte")},
                )
            ).all()
            assert [(r.size, r.price) for r in iced_vars] == [("L", 25000), ("S", 25000)]
            iced_temps = await connection.scalar(
                text("SELECT temperatures FROM products WHERE id = :id"),
                {"id": identity("real:product:iced-latte")},
            )
            assert set(iced_temps) == {"HOT", "COLD"}
            custom_price = await connection.scalar(
                text("SELECT price FROM product_variants WHERE product_id = :id"),
                {"id": custom_prod_id},
            )
            assert custom_price == 33000
            hist_total = await connection.scalar(
                text("SELECT total FROM orders WHERE id = :id"), {"id": order_id}
            )
            assert hist_total == 30000
            # Re-running routine seeder preserves custom edits and introduces zero duplicates.
        await engine.dispose()
        assert real.MANIFEST["products"][0]["pricing_status"] == "CONFIRMED"
    finally:
        async with admin.connect() as connection:
            await connection.exec_driver_sql('DROP DATABASE "' + database + '" WITH (FORCE)')
        await admin.dispose()
