"""Durable at-least-once Telegram outbox; never couples order commit to network success."""
import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import FSInputFile
from sqlalchemy import select

from app.bot.ui import MENU, html_pages, inline, money, send_styled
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
            if job.required_role == "ADMIN" and (job.event == "SUPPORT" or job.text.startswith("Yangi murojaat.")):
                from app.modules import telegram_admin
                if not (await telegram_admin.preferences(db, user)).support:
                    job.sent_at, job.last_error = m.now(), "SKIPPED_PREFERENCE"
                    return True
            if job.order_id:
                from app.bot.admin import keyboard, order_card
                from app.modules import files, orders, telegram_admin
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
                    event = job.event or orders.notification_event(job.text.rsplit(": ", 1)[-1])
                    enabled = pref.new_orders if event == "NEW" else pref.completed if event == "COMPLETED" else pref.receipts if event == "RECEIPT" else True
                    if not enabled:
                        job.sent_at, job.last_error = m.now(), "SKIPPED_PREFERENCE"
                        return True
                    text, rows = await order_card(db, user, order.id, new_order=event == "NEW" and order.status == "NEW")
                    text = html_pages(text)[0]
                    rows.insert(0, [("📦 Buyurtma tafsilotlari", "order:"+order.id)])
                    if job.telegram_chat_id != user.telegram_id:
                        job.telegram_message_id = job.telegram_location_message_id = job.telegram_receipt_message_id = None
                    previous = await db.scalar(select(m.Notification).where(m.Notification.user_id == user.id, m.Notification.order_id == order.id, m.Notification.telegram_chat_id == user.telegram_id, m.Notification.telegram_message_id.is_not(None)).order_by(m.Notification.created_at.desc(), m.Notification.id).limit(1))
                    message_id = job.telegram_message_id or (previous.telegram_message_id if previous else None)
                    job.telegram_chat_id = user.telegram_id
                    if message_id:
                        try:
                            await send_styled(bot.edit_message_text, chat_id=user.telegram_id, message_id=message_id, text=text, parse_mode="HTML", reply_markup=keyboard(rows))
                            job.telegram_message_id = message_id
                        except TelegramBadRequest as exc:
                            if "message is not modified" in str(exc).lower():
                                job.telegram_message_id = message_id
                            elif "not found" in str(exc).lower() or "can't be edited" in str(exc).lower():
                                sent = await send_styled(bot.send_message, user.telegram_id, text, parse_mode="HTML", reply_markup=keyboard(rows))
                                job.telegram_message_id = sent.message_id
                            else:
                                raise
                    else:
                        sent = await send_styled(bot.send_message, user.telegram_id, text, parse_mode="HTML", reply_markup=keyboard(rows))
                        job.telegram_message_id = sent.message_id
                    address = order.address_snapshot or {}
                    if event == "NEW" and not job.telegram_location_message_id and address.get("latitude") is not None and address.get("longitude") is not None:
                        location = await bot.send_location(user.telegram_id, latitude=address["latitude"], longitude=address["longitude"])
                        job.telegram_location_message_id = location.message_id
                    if event == "RECEIPT" and not job.telegram_receipt_message_id:
                        payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
                        receipt = await db.get(m.Receipt, job.receipt_id) if job.receipt_id else await db.scalar(select(m.Receipt).where(m.Receipt.payment_id == payment.id).order_by(m.Receipt.created_at.desc()).limit(1)) if payment else None
                        if receipt and payment and receipt.payment_id == payment.id:
                            send = bot.send_photo if receipt.content_type.startswith("image/") else bot.send_document
                            delivered = await send(user.telegram_id, FSInputFile(files.resolve(receipt.path)), caption=f"🧾 {order.number} · {money(payment.amount)}")
                            job.telegram_receipt_message_id = delivered.message_id
                else:
                    event = job.event or ""
                    if user.role == "CUSTOMER" and event == "RECEIPT":
                        await bot.send_message(
                            user.telegram_id,
                            "✅ Chekingiz qabul qilindi!\n\n"
                            "⏳ To‘lovingiz admin tomonidan tekshirilmoqda. "
                            "Tasdiqlangandan so‘ng sizga xabar beramiz.",
                            reply_markup=MENU,
                        )
                    elif user.role == "CUSTOMER" and event in {
                        "PAYMENT_PAID",
                        "PAYMENT_REJECTED",
                    }:
                        payment = await db.scalar(
                            select(m.Payment).where(m.Payment.order_id == order.id)
                        )
                        if event == "PAYMENT_PAID":
                            await bot.send_message(
                                user.telegram_id,
                                "✅ <b>TO‘LOVINGIZ TASDIQLANDI!</b>\n\n"
                                "Buyurtmangiz qabul qilindi va tayyorlash jarayoniga o‘tkaziladi.",
                                parse_mode="HTML",
                                reply_markup=MENU,
                            )
                        elif payment is not None:
                            await bot.send_message(
                                user.telegram_id,
                                "❌ <b>TO‘LOVINGIZ TASDIQLANMADI</b>\n\n"
                                "Iltimos, to‘lovni tekshiring va to‘g‘ri chekni qayta yuboring.",
                                parse_mode="HTML",
                                reply_markup=inline(
                                    [[("📸 Chekni qayta yuborish", "receipt:" + payment.id)]]
                                ),
                            )
                        else:
                            raise RuntimeError("Order payment missing during customer notification")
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
