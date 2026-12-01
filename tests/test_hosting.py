import asyncio
import sys

import pytest

from app.core.config import Settings
from app.hosting import INIT_KEYS, commands, environments, supervise


def test_environments_separates_owner_and_runtime_secrets():
    init_env, runtime_env = environments({
        "MIGRATION_DATABASE_URL": "postgres://coffeeup_owner:ownerpass@dpg-test:5432/coffeeup",
        "APP_DATABASE_PASSWORD": "x" * 24,
        "BOOTSTRAP_ADMIN_LOGIN": "admin",
        "BOOTSTRAP_ADMIN_PASSWORD": "AdminPassword123!",
        "BOT_TOKEN": "123456:TEST_TOKEN",
        "STORAGE_PATH": "/var/data/coffeeup/files",
    })
    assert init_env["MIGRATION_DATABASE_URL"].startswith("postgresql+asyncpg://coffeeup_owner:ownerpass@")
    assert runtime_env["DATABASE_URL"].startswith("postgresql+asyncpg://coffeeup_app:")
    assert set(INIT_KEYS).isdisjoint(runtime_env)


def test_commands_validates_port_and_bot_token():
    cmds = commands({"PORT": "10000", "BOT_ENABLED": "true", "BOT_TOKEN": "123:abc"})
    assert len(cmds) == 2
    assert cmds[0][:4] == [sys.executable, "-m", "uvicorn", "app.main:app"]
    assert cmds[1] == [sys.executable, "-m", "app.bot"]

    api_only = commands({"PORT": "8080", "BOT_ENABLED": "false"})
    assert len(api_only) == 1

    with pytest.raises(ValueError, match="BOT_TOKEN"):
        commands({"PORT": "10000", "BOT_ENABLED": "true"})


def test_settings_accepts_json_and_csv_allowed_origins():
    assert Settings(allowed_origins='["https://coffeeup.uz"]').allowed_origins == ["https://coffeeup.uz"]
    assert Settings(allowed_origins="https://coffeeup.uz, https://api.coffeeup.uz").allowed_origins == [
        "https://coffeeup.uz",
        "https://api.coffeeup.uz",
    ]
    assert Settings(allowed_origins="").allowed_origins == []


async def test_supervise_stops_all_children_on_exit():
    stop = asyncio.Event()
    long_running = [sys.executable, "-c", "import time; time.sleep(30)"]
    short_failing = [sys.executable, "-c", "import sys; sys.exit(2)"]
    code = await supervise([long_running, short_failing], {"PATH": ""}, stop=stop, grace_seconds=2)
    assert code == 1
