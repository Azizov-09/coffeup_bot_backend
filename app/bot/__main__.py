import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import SimpleEventIsolation

from app.bot.admin import router as admin_router
from app.bot.handlers import router
from app.bot.worker import work
from app.core.config import settings
from app.db.session import engine


async def main() -> None:
    if not settings().bot_token:
        raise SystemExit("BLOCKED: BOT_TOKEN is not configured. No Telegram connection attempted.")
    bot = Bot(settings().bot_token)
    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
    dispatcher.include_router(admin_router)
    dispatcher.include_router(router)
    worker = asyncio.create_task(work(bot))
    try:
        await dispatcher.start_polling(bot, tasks_concurrency_limit=20)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
