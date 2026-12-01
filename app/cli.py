import argparse
import asyncio
import getpass
import json
import secrets
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.errors import require
from app.core.security import passwords, revoke_sessions
from app.db import models as m
from app.db.session import SessionFactory, engine


async def admin(login: str, name: str, password: str) -> None:
    require(len(password) >= 12, "WEAK_PASSWORD", "Parol kamida 12 belgidan iborat bo‘lsin")
    async with SessionFactory.begin() as db:
        exists = await db.scalar(select(m.User).where(m.User.login == login.lower()))
        require(exists is None, "LOGIN_EXISTS", "Login mavjud")
        db.add(m.User(login=login.lower(), name=name, role="ADMIN", password_hash=passwords.hash(password)))
    print("Administrator created. No password is written to logs.")


async def seed() -> None:
    require(settings().environment == "development", "SEED_FORBIDDEN", "Seed faqat development uchun")
    async with SessionFactory.begin() as db:
        if not await db.scalar(select(m.Branch.id).limit(1)):
            db.add(m.Branch(name="Development filial", address="Toshkent (test)", latitude=41.3111, longitude=69.2797, opens_at="00:00", closes_at="00:00", active=True))
        category = await db.scalar(select(m.Category).where(m.Category.name == "Development kofe"))
        if not category:
            category = m.Category(name="Development kofe")
            db.add(category)
            await db.flush()
        product = await db.scalar(select(m.Product).where(m.Product.name == "Development Americano"))
        if not product:
            product = m.Product(category_id=category.id, name="Development Americano")
            db.add(product)
            await db.flush()
            for size, price in [("S", 18000), ("M", 22000), ("L", 26000)]:
                db.add(m.Variant(product_id=product.id, size=size, price=price))
    print("Idempotent development catalog seed completed. No accounts or payment destinations seeded.")


async def seed_acceptance() -> None:
    require(settings().environment == "development", "SEED_FORBIDDEN", "Acceptance accounts are development-only")
    await seed()
    credentials = []
    async with SessionFactory.begin() as db:
        branch = await db.scalar(select(m.Branch).where(m.Branch.name == "Development filial"))
        if not branch:
            branch = m.Branch(name="Development filial", address="SYNTHETIC DEVELOPMENT ONLY", latitude=41.3111, longitude=69.2797, opens_at="00:00", closes_at="00:00")
            db.add(branch)
            await db.flush()
        for login_name, role in [("dev_admin", "ADMIN"), ("dev_operator", "OPERATOR"), ("dev_barista", "BARISTA"), ("dev_customer", "CUSTOMER")]:
            password = secrets.token_urlsafe(24)
            user = await db.scalar(select(m.User).where(m.User.login == login_name))
            if user is None:
                user = m.User(login=login_name, name="DEVELOPMENT ONLY "+role, role=role, password_hash=passwords.hash(password))
                db.add(user)
                await db.flush()
            else:
                require(user.name.startswith("DEVELOPMENT ONLY"), "EXISTING_ACCOUNT", "Existing account is not an acceptance fixture")
                user.password_hash = passwords.hash(password)
                user.active = True
                user.role = role
                await revoke_sessions(db, user.id)
            if role != "CUSTOMER" and not await db.get(m.Assignment, (user.id, branch.id)):
                db.add(m.Assignment(user_id=user.id, branch_id=branch.id))
            credentials.append({"login": login_name, "password": password, "role": role, "user_id": user.id, "branch_id": branch.id})
    target = Path(".local/credentials.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps({"environment": "development", "accounts": credentials}, indent=2)+"\n", encoding="utf-8")
    print("Development accounts created. Local credentials: backend/.local/credentials.json (Git ignored).")


async def provision(password: str) -> None:
    require(len(password) >= 24, "WEAK_DATABASE_PASSWORD", "Database password must have at least 24 characters")
    owner = create_async_engine(settings().migration_database_url or settings().database_url, echo=False)
    try:
        async with owner.begin() as connection:
            exists = await connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = 'coffeeup_app'"))
            template = "ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L" if exists else "CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L"
            ddl = await connection.scalar(text("SELECT format(CAST(:template AS text), 'coffeeup_app', CAST(:password AS text))"), {"template": template, "password": password})
            await connection.exec_driver_sql(ddl)
            await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            await connection.execute(text("GRANT USAGE ON SCHEMA public TO coffeeup_app"))
            await connection.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO coffeeup_app"))
            await connection.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO coffeeup_app"))
            for table in ("audit_logs", "order_items", "order_status_history", "bonus_transactions"):
                if await connection.scalar(text("SELECT to_regclass(:table)"), {"table": table}):
                    await connection.exec_driver_sql(f"REVOKE UPDATE, DELETE ON {table} FROM coffeeup_app")
        print("Restricted runtime role provisioned. Credentials are not logged.")
    except Exception:
        raise SystemExit("Database role provisioning failed; check owner access. Credentials suppressed.") from None
    finally:
        await owner.dispose()


async def run(args) -> None:
    try:
        if args.command == "create-admin":
            password = getpass.getpass("New administrator password: ")
            require(password == getpass.getpass("Confirm password: "), "PASSWORD_MISMATCH", "Parollar bir xil emas")
            await admin(args.login, args.name, password)
        elif args.command == "seed-dev":
            await seed()
        elif args.command == "seed-acceptance":
            await seed_acceptance()
        elif args.command == "provision-db":
            secret = settings().app_database_password
            await provision(secret.get_secret_value() if secret else getpass.getpass("Runtime database password: "))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-admin")
    create.add_argument("--login", required=True)
    create.add_argument("--name", default="Administrator")
    commands.add_parser("seed-dev")
    commands.add_parser("seed-acceptance")
    commands.add_parser("provision-db")
    asyncio.run(run(parser.parse_args()))
