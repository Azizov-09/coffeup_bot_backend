import errno
import inspect
import logging
import os
import secrets
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from asyncpg import connect_utils
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app import cli, hosting
from app.core.config import settings
from app.db.diagnostics import error_metadata


def test_error_metadata_distinguishes_local_network_and_sql_without_secrets():
    secret = "must-never-appear-in-diagnostics"
    local = PermissionError(errno.EACCES, secret, "/root/.postgresql/" + secret)
    assert "category=local-filesystem" in error_metadata(local)
    assert "errno=13" in error_metadata(local)
    network = PermissionError(errno.EACCES, secret)
    assert "category=os-permission" in error_metadata(network)
    assert "category=network-or-os" in error_metadata(ConnectionRefusedError(errno.ECONNREFUSED, secret))

    class InsufficientPrivilegeError(Exception):
        sqlstate = "42501"

    sql = DBAPIError(secret, {"password": secret}, InsufficientPrivilegeError(secret))
    metadata = error_metadata(sql)
    assert "category=postgresql-permission" in metadata
    assert "exception=InsufficientPrivilegeError" in metadata
    assert "sqlstate=42501" in metadata
    for error in (local, network, sql):
        assert secret not in error_metadata(error)
        assert "/root" not in error_metadata(error)


async def test_spawn_resets_home_before_dropping_uid(monkeypatch):
    mock_spawn = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(hosting.sys, "platform", "linux")
        patch.setattr(hosting.asyncio, "create_subprocess_exec", mock_spawn)
        source = {"HOME": "/root", "PATH": "/bin"}
        await hosting.spawn(["python", "-m", "app.cli"], source, True)
    options = mock_spawn.call_args.kwargs
    assert options["env"]["HOME"] == "/home/coffeeup"
    assert options["env"]["USER"] == options["env"]["LOGNAME"] == "coffeeup"
    assert options["user"] == options["group"] == 10001
    assert options["extra_groups"] == []
    assert source["HOME"] == "/root"


@pytest.mark.parametrize("command", ["provision-db", "seed-dev"])
async def test_hosting_cli_scopes_initialization_secrets(monkeypatch, command):
    initialization = {"MIGRATION_DATABASE_URL": "owner-secret"}
    disk_root = Path(".cache/render-disk").resolve()
    runtime = {"DATABASE_URL": "runtime-secret", "STORAGE_PATH": str(disk_root / "files")}
    process = SimpleNamespace(wait=AsyncMock(return_value=0))
    mock_spawn = AsyncMock(return_value=process)
    with monkeypatch.context() as patch:
        patch.setattr(hosting.sys, "platform", "linux")
        patch.setattr(hosting, "os", SimpleNamespace(name="posix", geteuid=lambda: 0, environ={}))
        patch.setattr(hosting, "DATA_ROOT", disk_root)
        patch.setattr(hosting, "environments", lambda _: (initialization, runtime))
        patch.setattr(hosting, "prepare_disk", lambda: None)
        patch.setattr(hosting, "spawn", mock_spawn)
        assert await hosting.main(["cli", command]) == 0
    assert mock_spawn.call_args.args[1] == (initialization if command == "provision-db" else runtime)
    assert mock_spawn.call_args.kwargs["drop_privileges"] is True


@pytest.mark.parametrize("ssl_mode", ["prefer", "require"])
def test_asyncpg_tls_setup_fails_before_network_with_inaccessible_home(monkeypatch, ssl_mode):
    arguments = dict.fromkeys(inspect.signature(connect_utils._parse_connect_dsn_and_args).parameters)
    arguments.update(host="127.0.0.1", port=5432, user="test", password="test", database="test", ssl=ssl_mode)

    def home_file(filename):
        if os.environ.get("HOME") == "/root":
            raise PermissionError(errno.EACCES, "denied", "/root/.postgresql/" + filename)
        return Path(".cache/no-client-tls") / filename

    monkeypatch.setattr(connect_utils, "_dot_postgresql_path", home_file)
    monkeypatch.setenv("HOME", "/root")
    with pytest.raises(PermissionError):
        connect_utils._parse_connect_dsn_and_args(**arguments)
    monkeypatch.setenv("HOME", hosting.CHILD_HOME)
    # Parsing requires no TCP connection; TLS remains enabled.
    _, params = connect_utils._parse_connect_dsn_and_args(**arguments)
    assert params.ssl is not False


async def test_provision_connection_failure_reports_stage_without_secret(monkeypatch):
    secret = "never-log-this-password-or-url"
    fake = SimpleNamespace(begin=lambda: SimpleNamespace(), dispose=AsyncMock())

    class FailedConnection:
        async def __aenter__(self):
            raise PermissionError(errno.EACCES, secret, "/root/.postgresql/" + secret)

        async def __aexit__(self, *args):
            pass

    fake.begin = FailedConnection
    monkeypatch.setattr(cli, "create_async_engine", lambda *args, **kwargs: fake)
    with pytest.raises(SystemExit) as caught:
        await cli.provision(secret)
    assert "stage=owner-connect" in str(caught.value)
    assert "category=local-filesystem" in str(caught.value)
    assert secret not in str(caught.value)
    fake.dispose.assert_awaited_once()


@pytest.mark.skipif(os.environ.get("RUN_PROVISION_INTEGRATION") != "1", reason="Requires isolated provisioning cluster")
async def test_managed_owner_repeat_provision_and_runtime_security(monkeypatch, caplog):
    url = settings().database_url
    owner = create_async_engine(url, hide_parameters=True)
    # Never change the runtime role shared by a developer's normal cluster.
    assert owner.url.host == "127.0.0.1" and owner.url.port == 55433
    assert owner.url.database == "coffeeup_render_test"
    password = secrets.token_urlsafe(32)
    monkeypatch.setattr(cli, "settings", lambda: SimpleNamespace(migration_database_url=url, database_url=url))
    caplog.set_level(logging.INFO)
    try:
        async with owner.connect() as conn:
            assert not await conn.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user"))
            assert await conn.scalar(text("SELECT rolcreaterole FROM pg_roles WHERE rolname=current_user"))
        await cli.provision(password)
        await cli.provision(password)  # ALTER ROLE under a non-superuser managed owner.
        statements = []
        original_engine = cli.create_async_engine

        def monitored_engine(*args, **kwargs):
            result = original_engine(*args, **kwargs)
            event.listen(result.sync_engine, "before_cursor_execute", lambda conn, cursor, statement, *rest: statements.append(statement))
            return result

        with monkeypatch.context() as patch:
            patch.setattr(cli, "create_async_engine", monitored_engine)
            await cli.provision(password, check_only=True)
        assert statements and all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
        runtime = create_async_engine(owner.url.set(username="coffeeup_app", password=password), hide_parameters=True)
        try:
            async with runtime.connect() as conn:
                assert await conn.scalar(text("SELECT count(*) FROM alembic_version")) == 1
                assert await conn.scalar(text("SELECT has_table_privilege('users', 'UPDATE')"))
                for table in cli.HISTORY_TABLES:
                    assert not await conn.scalar(text("SELECT has_table_privilege(:table, 'UPDATE')"), {"table": table})
                    assert not await conn.scalar(text("SELECT has_table_privilege(:table, 'DELETE')"), {"table": table})
                with pytest.raises(ValueError, match="CREATEROLE"):
                    await cli.owner_checks(conn)
            for statement in ("CREATE TABLE public.forbidden_test(id int)", "CREATE ROLE forbidden_test"):
                async with runtime.connect() as conn:
                    with pytest.raises(DBAPIError) as caught:
                        await conn.execute(text(statement))
                    assert caught.value.orig.sqlstate == "42501"
        finally:
            await runtime.dispose()
        async with owner.connect() as conn:
            # This transaction rolls back; do not leave an elevated runtime role.
            await conn.execute(text("ALTER ROLE coffeeup_app CREATEDB"))
            with pytest.raises(ValueError, match="elevated"):
                await cli.restricted_role(conn)
    finally:
        await owner.dispose()
    assert password not in caplog.text
