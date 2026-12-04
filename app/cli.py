import argparse
import asyncio
import getpass
import json
import logging
import secrets
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.errors import require
from app.core.security import passwords, revoke_sessions
from app.db import models as m
from app.db.diagnostics import error_metadata
from app.db.session import SessionFactory, engine

LOG = logging.getLogger(__name__)
HISTORY_TABLES = ("audit_logs", "order_items", "order_status_history", "bonus_transactions")


async def owner_checks(connection) -> None:
    checks = (await connection.execute(text("""
        SELECT r.rolsuper OR r.rolcreaterole AS can_manage_roles,
               pg_has_role(current_user, d.datdba, 'USAGE') AS database_owner,
               pg_has_role(current_user, n.nspowner, 'USAGE') AS schema_owner,
               has_schema_privilege(current_user, n.oid, 'USAGE') AS schema_usage,
               has_schema_privilege(current_user, n.oid, 'CREATE') AS schema_create
        FROM pg_roles r, pg_database d, pg_namespace n
        WHERE r.rolname = current_user AND d.datname = current_database() AND n.nspname = 'public'
    """))).mappings().one()
    LOG.info("Database owner checks %s", " ".join(f"{key}={bool(value)}" for key, value in checks.items()))
    if not all(checks.values()):
        raise ValueError("Migration role requires database/schema ownership and CREATEROLE")


async def restricted_role(connection) -> bool:
    role = (await connection.execute(text("""
        SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls,
               EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid) AS memberships
        FROM pg_roles r WHERE rolname = 'coffeeup_app'
    """))).mappings().one_or_none()
    if role is not None and any(role.values()):
        raise ValueError("Runtime role has unexpected elevated attributes or memberships")
    return role is not None


async def runtime_checks(url) -> None:
    runtime = create_async_engine(url, echo=False, hide_parameters=True)
    try:
        async with runtime.connect() as connection:
            if not await restricted_role(connection):
                raise ValueError("Restricted runtime role is missing")
            checks = (await connection.execute(text("""
                SELECT current_user = 'coffeeup_app' AS restricted_login,
                       has_schema_privilege('public', 'USAGE') AS schema_usage,
                       NOT has_schema_privilege('public', 'CREATE') AS no_schema_create,
                       NOT has_database_privilege(current_database(), 'CREATE') AS no_database_create,
                       NOT EXISTS (
                           SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                           WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                             AND pg_has_role(current_user, c.relowner, 'USAGE')
                       ) AS no_object_ownership
            """))).mappings().one()
            LOG.info("Database runtime checks connected=True %s", " ".join(f"{key}={bool(value)}" for key, value in checks.items()))
            if not all(checks.values()):
                raise ValueError("Runtime database privileges are not restricted")
            tables = (await connection.execute(text("""
                SELECT c.relname,
                       has_table_privilege(c.oid, 'SELECT') AND has_table_privilege(c.oid, 'INSERT') AS read_insert,
                       has_table_privilege(c.oid, 'UPDATE') AS can_update,
                       has_table_privilege(c.oid, 'DELETE') AS can_delete
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
            """))).mappings().all()
            permissions_ok = all(
                row["read_insert"] and row["can_update"] == (row["relname"] not in HISTORY_TABLES)
                and row["can_delete"] == (row["relname"] not in HISTORY_TABLES)
                for row in tables
            )
            LOG.info("Database runtime table checks tables=%s permissions_ok=%s", len(tables), permissions_ok)
            if not permissions_ok:
                raise ValueError("Runtime table permissions do not match the application policy")
    finally:
        await runtime.dispose()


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


async def provision(password: str, *, check_only: bool = False) -> None:
    owner = None
    stage = "owner-configuration"
    try:
        require(len(password) >= 24, "WEAK_DATABASE_PASSWORD", "Database password must have at least 24 characters")
        owner = create_async_engine(settings().migration_database_url or settings().database_url, echo=False, hide_parameters=True)
        stage = "owner-connect"
        async with owner.begin() as connection:
            LOG.info("Database stage=%s connected=True", stage)
            stage = "owner-permissions"
            await owner_checks(connection)
            stage = "runtime-role-inspection"
            exists = await restricted_role(connection)
            if not check_only:
                stage = "alter-runtime-role" if exists else "create-runtime-role"
                # CREATE defaults exclude superuser/replication/BYPASSRLS. Explicitly
                # altering these attributes requires privileges managed owners lack.
                template = "ALTER ROLE %I LOGIN PASSWORD %L" if exists else "CREATE ROLE %I LOGIN NOCREATEDB NOCREATEROLE PASSWORD %L"
                ddl = await connection.scalar(text("SELECT format(CAST(:template AS text), 'coffeeup_app', CAST(:password AS text))"), {"template": template, "password": password})
                await connection.exec_driver_sql(ddl)
                await restricted_role(connection)
                stage = "schema-permissions"
                # PUBLIC is an ACL grantee, not a role accepted by has_schema_privilege.
                await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
                await connection.execute(text("GRANT USAGE ON SCHEMA public TO coffeeup_app"))
                stage = "table-permissions"
                await connection.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO coffeeup_app"))
                stage = "default-permissions"
                await connection.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO coffeeup_app"))
                for table in HISTORY_TABLES:
                    stage = "history-permissions-" + table
                    if await connection.scalar(text("SELECT to_regclass(:table)"), {"table": "public." + table}):
                        await connection.exec_driver_sql(f"REVOKE UPDATE, DELETE ON public.{table} FROM coffeeup_app")
            stage = "owner-commit"
        stage = "runtime-connect-and-permissions"
        await runtime_checks(owner.url.set(username="coffeeup_app", password=password))
        print("Restricted runtime role verified. Credentials are not logged." if check_only else "Restricted runtime role provisioned and verified. Credentials are not logged.")
    except Exception as exc:
        raise SystemExit(f"Database role provisioning failed stage={stage} {error_metadata(exc)}. Credentials suppressed.") from None
    finally:
        if owner is not None:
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
            await provision(secret.get_secret_value() if secret else getpass.getpass("Runtime database password: "), check_only=args.check_only)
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
    logging.basicConfig(level=logging.INFO)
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
    provision_parser = commands.add_parser("provision-db")
    provision_parser.add_argument("--check-only", action="store_true", help="Verify owner/runtime connectivity and permissions without changing the database")
    commands.add_parser("refresh-demo-menu")
    for command_name in ("link-admin-telegram", "unlink-admin-telegram"):
        link_parser = commands.add_parser(command_name)
        link_parser.add_argument("--login", required=True)
        if command_name == "link-admin-telegram":
            link_parser.add_argument("--bot-username", required=True, type=lambda value: value.lstrip("@"))
    asyncio.run(run(parser.parse_args()))
