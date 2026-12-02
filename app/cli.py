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
    from app.seeders import run as seed_run
    await seed_run("catalog")
    print("Idempotent catalog seeder completed.")


async def seed_acceptance() -> None:
    require(settings().environment == "development", "SEED_FORBIDDEN", "Acceptance accounts are development-only")
    await seed()
    credentials = []
    async with SessionFactory.begin() as db:
        branch_record = await db.get(m.SeedRecord, "branch:tashkent")
        assert branch_record is not None
        branch = await db.get(m.Branch, branch_record.resource_id)
        assert branch is not None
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
            if await connection.scalar(text("SELECT has_schema_privilege('PUBLIC', 'public', 'CREATE')")):
                await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            await connection.execute(text("GRANT USAGE ON SCHEMA public TO coffeeup_app"))
            await connection.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO coffeeup_app"))
            await connection.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO coffeeup_app"))
            for table in ("audit_logs", "order_items", "order_status_history", "bonus_transactions"):
                if await connection.scalar(text("SELECT to_regclass(:table)"), {"table": table}):
                    await connection.exec_driver_sql(f"REVOKE UPDATE, DELETE ON {table} FROM coffeeup_app")
        print("Restricted runtime role provisioned. Credentials are not logged.")
    except Exception as exc:
        raise SystemExit(f"Database role provisioning failed ({type(exc).__name__}); check owner access. Credentials suppressed.") from None
    finally:
        await owner.dispose()


async def run(args) -> None:
    try:
        if args.command == "create-admin":
            password = getpass.getpass("New administrator password: ")
            require(password == getpass.getpass("Confirm password: "), "PASSWORD_MISMATCH", "Parollar bir xil emas")
            await admin(args.login, args.name, password)
        elif args.command == "seed-dev":
            if args.real:
                from app.seeders.real import run as real_seed
                result = await real_seed(dry_run=args.dry_run, update=args.update, archive_demo=args.archive_demo, allow_production=args.allow_production)
                print(json.dumps(result, ensure_ascii=True, indent=2))
            else:
                require(not any((args.dry_run, args.update, args.archive_demo, args.allow_production)), "REAL_CATALOG_REQUIRED", "Bu parametrlar --real bilan ishlaydi")
                await seed()
        elif args.command == "seed-acceptance":
            await seed_acceptance()
        elif args.command == "provision-db":
            secret = settings().app_database_password
            await provision(secret.get_secret_value() if secret else getpass.getpass("Runtime database password: "))
        elif args.command in {"seed-users", "seed-demo"}:
            from app.seeders import run as seed_run
            result = await seed_run("users" if args.command == "seed-users" else "demo", credentials_path=args.credentials_path)
            print("Seeder completed:", ", ".join(result["accounts"]))
            print("Initial password file:", args.credentials_path, "(private; existing passwords preserved).")
        elif args.command == "refresh-demo-menu":
            from app.demo import refresh_menu
            await refresh_menu()
        elif args.command in {"link-admin-telegram", "unlink-admin-telegram"}:
            from app.modules import telegram_admin
            async with SessionFactory.begin() as db:
                if args.command == "link-admin-telegram":
                    token = await telegram_admin.issue(db, args.login)
                else:
                    await telegram_admin.unlink(db, args.login)
            if args.command == "link-admin-telegram":
                print("Single-use link expires in 10 minutes. Open only in your private bot chat:")
                print(f"https://t.me/{args.bot_username}?start=admin_{token}")
            else:
                print("Administrator Telegram access revoked.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-admin")
    create.add_argument("--login", required=True)
    create.add_argument("--name", default="Administrator")
    real_parser = commands.add_parser("seed-dev")
    for flag in ("real", "dry-run", "update", "archive-demo", "allow-production"):
        real_parser.add_argument("--"+flag, action="store_true")
    for command_name in ("seed-users", "seed-demo"):
        seed_parser = commands.add_parser(command_name)
        seed_parser.add_argument("--credentials-path", type=Path, default=Path(".local/demo-credentials.json"))
    commands.add_parser("seed-acceptance")
    commands.add_parser("provision-db")
    commands.add_parser("refresh-demo-menu")
    for command_name in ("link-admin-telegram", "unlink-admin-telegram"):
        link_parser = commands.add_parser(command_name)
        link_parser.add_argument("--login", required=True)
        if command_name == "link-admin-telegram":
            link_parser.add_argument("--bot-username", required=True, type=lambda value: value.lstrip("@"))
    asyncio.run(run(parser.parse_args()))
