"""Render entry point: privileged initialization, then two unprivileged services."""
import asyncio
import logging
import os
import signal
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from sqlalchemy.engine import make_url

from app.core.config import normalize_postgres_url
from app.db.diagnostics import error_metadata

LOG = logging.getLogger(__name__)
DATA_ROOT = Path("/var/data/coffeeup")
UID = GID = 10001
CHILD_HOME = "/home/coffeeup"
INIT_KEYS = {"MIGRATION_DATABASE_URL", "APP_DATABASE_PASSWORD", "BOOTSTRAP_ADMIN_LOGIN", "BOOTSTRAP_ADMIN_PASSWORD"}


def environments(source: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The API and bot receive the restricted database role, never owner secrets."""
    owner = make_url(normalize_postgres_url(source["MIGRATION_DATABASE_URL"]))
    if owner.drivername != "postgresql+asyncpg":
        raise ValueError("PostgreSQL is required")
    password = source["APP_DATABASE_PASSWORD"]
    if len(password) < 24 or not source.get("BOOTSTRAP_ADMIN_LOGIN") or len(source.get("BOOTSTRAP_ADMIN_PASSWORD", "")) < 12:
        raise ValueError("Database and bootstrap admin secrets must be configured")
    runtime = {key: value for key, value in source.items() if key not in INIT_KEYS}
    runtime["DATABASE_URL"] = owner.set(username="coffeeup_app", password=password).render_as_string(hide_password=False)
    initialization = dict(runtime)
    initialization.update({key: source[key] for key in INIT_KEYS})
    initialization["MIGRATION_DATABASE_URL"] = owner.render_as_string(hide_password=False)
    return initialization, runtime


def commands(source: Mapping[str, str]) -> list[list[str]]:
    port = int(source.get("PORT", "10000"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid PORT")
    result = [[sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", str(port), "--no-proxy-headers"]]
    enabled = source.get("BOT_ENABLED", "true").lower()
    if enabled not in {"true", "false"}:
        raise ValueError("BOT_ENABLED must be true or false")
    if enabled == "true":
        if not source.get("BOT_TOKEN"):
            raise ValueError("BOT_TOKEN is required when BOT_ENABLED=true")
        result.append([sys.executable, "-m", "app.bot"])
    return result


def prepare_disk() -> None:
    if sys.platform == "win32":
        raise ValueError("Use Dockerfile.render for the Render entry point")
    for path in (DATA_ROOT, DATA_ROOT / "files", DATA_ROOT / "seeds"):
        if path.is_symlink():
            raise ValueError("Unexpected persistent storage path")
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if sys.platform != "win32":
            os.chown(path, UID, GID)
        path.chmod(0o700)


async def spawn(command: Sequence[str], environment: Mapping[str, str], drop_privileges: bool) -> asyncio.subprocess.Process:
    if drop_privileges:
        if sys.platform != "win32":
            child_environment = dict(environment)
            # setuid does not reset HOME. asyncpg probes ~/.postgresql for TLS files.
            child_environment.update(HOME=CHILD_HOME, USER="coffeeup", LOGNAME="coffeeup")
            return await asyncio.create_subprocess_exec(*command, env=child_environment, user=UID, group=GID, extra_groups=[])
        raise ValueError("Use Dockerfile.render for the Render entry point")
    return await asyncio.create_subprocess_exec(*command, env=dict(environment))


async def supervise(command_list: Sequence[Sequence[str]], environment: Mapping[str, str], *,
                    drop_privileges: bool = False, stop: asyncio.Event | None = None,
                    grace_seconds: float = 20) -> int:
    """Stop all children on SIGTERM or if any required child exits."""
    stopped = stop if stop is not None else asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = []
    if stop is None:
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(signum, stopped.set)
            signals.append(signum)
    processes: list[asyncio.subprocess.Process] = []
    waits: list[asyncio.Task[object]] = []
    exit_code = 0
    try:
        for command in command_list:
            processes.append(await spawn(command, environment, drop_privileges))
        waits = [asyncio.create_task(process.wait()) for process in processes]
        shutdown = asyncio.create_task(stopped.wait())
        waits.append(shutdown)
        done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        if shutdown not in done:
            exit_code = 1
            LOG.error("A required service exited; stopping the complete service")
    finally:
        for process in processes:
            if process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
        try:
            await asyncio.wait_for(asyncio.gather(*(process.wait() for process in processes)), timeout=grace_seconds)
        except TimeoutError:
            for process in processes:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
            await asyncio.gather(*(process.wait() for process in processes))
        for task in waits:
            task.cancel()
        await asyncio.gather(*waits, return_exceptions=True)
        for signum in signals:
            loop.remove_signal_handler(signum)
    return exit_code


async def main(cli_arguments: Sequence[str] = ()) -> int:
    if sys.platform == "win32":
        raise ValueError("Use Dockerfile.render for the Render entry point")
    if os.name != "posix" or os.geteuid() != 0:
        raise ValueError("Use Dockerfile.render for the Render entry point")
    initialization, runtime = environments(os.environ)
    if Path(runtime.get("STORAGE_PATH", "")).resolve() != DATA_ROOT / "files":
        raise ValueError("Render STORAGE_PATH must point to the persistent files directory")
    prepare_disk()
    if cli_arguments:
        if cli_arguments[0] != "cli" or len(cli_arguments) < 2:
            raise ValueError("Usage: python -m app.hosting cli <app.cli command>")
        cli_environment = initialization if cli_arguments[1] == "provision-db" else runtime
        process = await spawn([sys.executable, "-m", "app.cli", *cli_arguments[1:]], cli_environment, drop_privileges=True)
        return await process.wait()
    children = commands(runtime)
    for stage, arguments in (
        ("provision-before-migrations", ("app.cli", "provision-db")),
        ("migrations", ("alembic", "upgrade", "head")),
        ("provision-after-migrations", ("app.cli", "provision-db")),
        ("bootstrap-admin", ("app.bootstrap_admin",)),
    ):
        LOG.info("Render initialization stage=%s", stage)
        process = await spawn([sys.executable, "-m", *arguments], initialization, drop_privileges=True)
        exit_code = await process.wait()
        if exit_code:
            LOG.error("Render initialization failed stage=%s exit_code=%s", stage, exit_code)
            raise RuntimeError("Database initialization failed; services were not started")
    del initialization
    if runtime.get("SEED_REAL_CATALOG", "").lower() == "true":
        process = await spawn([sys.executable, "-m", "app.cli", "seed-dev", "--real", "--allow-production"], runtime, drop_privileges=True)
        if await process.wait():
            raise RuntimeError("Explicit real catalog seed failed")
    LOG.info("Database ready; starting API and optional bot as uid %s", UID)
    return await supervise(children, runtime, drop_privileges=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        code = asyncio.run(main(sys.argv[1:]))
    except Exception as exc:
        # Configuration and database exceptions may contain connection secrets.
        LOG.error("Render startup failed %s. Check deployment configuration.", error_metadata(exc))
        code = 1
    raise SystemExit(code)
