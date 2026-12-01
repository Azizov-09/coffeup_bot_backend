"""Backward-compatible entry point for the catalog seeder."""
from app.seeders import run


async def refresh_menu() -> None:
    await run("catalog")
    print("Idempotent catalog seeder completed.")
