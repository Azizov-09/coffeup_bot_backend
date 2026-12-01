"""Explicit PostgreSQL seeders. Never run automatically at application startup."""
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.core.config import settings
from app.core.errors import require
from app.db.session import SessionFactory
from app.seeders import catalog, examples, users


def private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        username = os.environ["USERDOMAIN"]+"\\"+os.environ["USERNAME"]
        subprocess.run(["icacls", str(path.resolve()), "/inheritance:r", "/grant:r", username+":(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"], check=True, capture_output=True)
    else:
        path.chmod(0o700)


async def run(mode: str = "demo", *, factory: Any = SessionFactory, credentials_path: Path = Path(".local/demo-credentials.json")) -> dict[str, Any]:
    require(settings().environment == "development", "SEED_FORBIDDEN", "Seeder faqat development muhitida ishlaydi")
    require(mode in {"catalog", "users", "demo"}, "INVALID_SEED", "Seeder turi noto‘g‘ri")
    credentials: dict[str, Any] = {}
    if mode != "catalog":
        private_directory(credentials_path.parent)
    async with factory.begin() as db:
        await db.execute(text("SELECT pg_advisory_xact_lock(76002001)"))
        if mode != "catalog" and credentials_path.exists():
            credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
        db.info["suppress_notifications"] = True
        ids = await catalog.seed(db)
        if mode != "catalog":
            accounts = await users.seed(db, ids["branch"], credentials)
            if mode == "demo":
                await examples.seed(db, ids, accounts)
            temporary = credentials_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(credentials, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
            if os.name != "nt":
                temporary.chmod(0o600)
            temporary.replace(credentials_path)
    return {"mode": mode, "branch_id": ids["branch"], "accounts": [account[0] for account in users.ACCOUNTS] if mode != "catalog" else []}
