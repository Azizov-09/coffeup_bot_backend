"""Durable at-least-once Telegram outbox; never couples order commit to network success."""
import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import select

from app.db import models as m
from app.db.session import SessionFactory


async def deliver_one(bot: Bot, factory=SessionFactory) -> bool:
    async with factory.begin() as db:
        job = await db.scalar(select(m.Notification).where(m.Notification.sent_at.is_(None), m.Notification.attempts < 8, m.Notification.next_attempt <= m.now()).order_by(m.Notification.created_at).with_for_update(skip_locked=True).limit(1))
        if job is None:
            return False
        user = await db.get(m.User, job.user_id)
        if user is None or not user.active or not user.telegram_id or (job.campaign_id and not user.marketing_consent):
            job.sent_at = m.now()
            job.last_error = "SKIPPED_RECIPIENT"
            return True
        job.attempts += 1
        try:
            await bot.send_message(user.telegram_id, job.text)
            job.sent_at = m.now()
            job.last_error = None
        except TelegramRetryAfter as exc:
            job.next_attempt = m.now() + timedelta(seconds=max(1, exc.retry_after))
            job.last_error = "RATE_LIMIT"
        except (TelegramForbiddenError, TelegramBadRequest):
            job.attempts = 8
            job.last_error = "PERMANENT_TELEGRAM_ERROR"
        except Exception:
            job.next_attempt = m.now() + timedelta(seconds=min(3600, 2**job.attempts * 5))
            job.last_error = "TRANSIENT_TELEGRAM_ERROR"
        return True


async def work(bot: Bot) -> None:
    while True:
        try:
            processed = await deliver_one(bot)
            await asyncio.sleep(0.05 if processed else 1)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.getLogger(__name__).error("Outbox failure: %s", type(exc).__name__)
            await asyncio.sleep(5)
