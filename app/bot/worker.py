"""Durable at-least-once Telegram outbox; never couples order commit to network success."""
import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import select

from app.bot.ui import html_pages, send_styled
from app.core.errors import DomainError
from app.db import models as m
from app.db.session import SessionFactory


async def deliver_one(bot: Bot, factory=SessionFactory) -> bool:
    async with factory.begin() as db:
        job = await db.scalar(select(m.Notification).where(m.Notification.sent_at.is_(None), m.Notification.attempts < 8, m.Notification.next_attempt <= m.now()).order_by(m.Notification.created_at).with_for_update(skip_locked=True).limit(1))
        if job is None:
            return False
        user = await db.get(m.User, job.user_id)
        if user is None or not user.active or not user.telegram_id or (job.campaign_id and not user.marketing_consent) or (job.required_role and user.role != job.required_role):
            job.sent_at = m.now()
            job.last_error = "SKIPPED_RECIPIENT"
            return True
        job.attempts += 1
        try:
            if job.required_role == "ADMIN" and job.text.startswith("Yangi murojaat."):
                from app.modules import telegram_admin
                if not (await telegram_admin.preferences(db, user)).support:
                    job.sent_at, job.last_error = m.now(), "SKIPPED_PREFERENCE"
                    return True
            if job.order_id:
                from app.bot.admin import keyboard, order_card
                from app.modules import orders, telegram_admin
                order = await db.get(m.Order, job.order_id)
                if order is None or (user.role == "CUSTOMER" and order.customer_id != user.id) or user.role not in {"CUSTOMER", "ADMIN", "OPERATOR", "BARISTA"}:
                    job.sent_at, job.last_error = m.now(), "SKIPPED_RECIPIENT"
                    return True
                try:
                    await orders.access(db, user, order)
                except DomainError:
                    job.sent_at, job.last_error = m.now(), "SKIPPED_RECIPIENT"
                    return True
                if user.role == "ADMIN":
                    pref = await telegram_admin.preferences(db, user)
                    enabled = pref.new_orders if job.text.endswith(": NEW") else pref.completed if job.text.endswith(": COMPLETED") else pref.receipts if "Chek" in job.text else True
                    if not enabled:
                        job.sent_at, job.last_error = m.now(), "SKIPPED_PREFERENCE"
                        return True
                    text, rows = await order_card(db, user, order.id)
                    text = html_pages(text)[0]
                    previous = await db.scalar(select(m.Notification).where(m.Notification.user_id == user.id, m.Notification.order_id == order.id, m.Notification.telegram_message_id.is_not(None), m.Notification.sent_at.is_not(None)).order_by(m.Notification.sent_at.desc()).limit(1))
                    if previous:
                        try:
                            await send_styled(bot.edit_message_text, chat_id=user.telegram_id, message_id=previous.telegram_message_id, text=text, parse_mode="HTML", reply_markup=keyboard(rows))
                            job.telegram_message_id = previous.telegram_message_id
                        except TelegramBadRequest as exc:
                            if "message is not modified" in str(exc).lower():
                                job.telegram_message_id = previous.telegram_message_id
                            elif "not found" in str(exc).lower() or "can't be edited" in str(exc).lower():
                                sent = await send_styled(bot.send_message, user.telegram_id, text, parse_mode="HTML", reply_markup=keyboard(rows))
                                job.telegram_message_id = sent.message_id
                            else:
                                raise
                    else:
                        sent = await send_styled(bot.send_message, user.telegram_id, text, parse_mode="HTML", reply_markup=keyboard(rows))
                        job.telegram_message_id = sent.message_id
                else:
                    await bot.send_message(user.telegram_id, job.text)
            else:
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
