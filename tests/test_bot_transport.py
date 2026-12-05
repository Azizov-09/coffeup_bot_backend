import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message
from PIL import Image
from sqlalchemy import func, select

from app.bot import handlers
from app.bot.ui import MENU, inline
from app.core.business import DEFAULT_CONTACT_PHONE, display_contact_phone
from app.db import models as m


def message(text="", telegram_id=789123):
    event = MagicMock(spec=Message)
    event.from_user = SimpleNamespace(id=telegram_id, full_name="Offline Telegram test")
    event.chat = SimpleNamespace(type="private")
    event.text = text
    event.photo = event.document = event.contact = event.location = None
    event.answer = AsyncMock()
    event.answer_document = AsyncMock()
    event.answer_photo = AsyncMock()
    return event


def context():
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=789123, user_id=789123))


async def callback(msg, state, bot, data):
    event = MagicMock(spec=CallbackQuery)
    event.message = msg
    event.from_user = msg.from_user
    event.answer = AsyncMock()
    event.data = data
    await handlers.on_callback(event, state, bot)


def assert_clickable_phone(call, expected=DEFAULT_CONTACT_PHONE):
    text = call.args[0]
    phone = next(entity for entity in call.kwargs["entities"] if entity.type == "phone_number")
    encoded = text.encode("utf-16-le")
    assert encoded[phone.offset * 2:(phone.offset + phone.length) * 2].decode("utf-16-le") == display_contact_phone(expected)
    assert call.kwargs["parse_mode"] is None


async def test_offline_bot_registration_contact_catalog_cart_checkout_tracking(seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    state, bot, msg = context(), AsyncMock(spec=Bot), message("/start")
    await handlers.on_message(msg, state, bot)
    assert "COFFEEUP" in msg.answer.call_args.args[0]
    # Telegram sends the full decorated label; it must still enter the order flow.
    msg.text = MENU.keyboard[0][0].text
    await handlers.on_message(msg, state, bot)
    markup = msg.answer.call_args.kwargs["reply_markup"]
    assert any(button.callback_data == "branch:"+seed["branch"] for row in markup.inline_keyboard for button in row)
    assert all(button.style == "primary" for row in markup.inline_keyboard for button in row)
    msg.text = ""
    msg.contact = SimpleNamespace(user_id=111, phone_number="998000000001")
    await handlers.on_message(msg, state, bot)
    assert "O‘z telefon" in msg.answer.call_args.args[0]
    msg.contact.user_id = msg.from_user.id
    await handlers.on_message(msg, state, bot)
    msg.contact = None
    async with factory.begin() as db:
        product = await db.get(m.Product, seed["product"])
        product.name = "Changed admin catalog visible in bot"
    for data in ("branch:"+seed["branch"], "product:"+seed["product"]):
        await callback(msg, state, bot, data)
    assert "Changed admin catalog" in msg.answer.call_args.args[0]
    for data in ("size:M", "temp:HOT", "sugar:0", "add", "checkout", "fulfill:PICKUP", "pay:CASH", "confirm", "confirm", "orderpage:0"):
        await callback(msg, state, bot, data)
        if data in {"confirm", "orderpage:0"}:
            assert_clickable_phone(msg.answer.call_args)
    async with factory() as db:
        user = await db.scalar(select(m.User).where(m.User.telegram_id == msg.from_user.id))
        assert user.phone == "+998000000001"
        assert await db.scalar(select(func.count()).select_from(m.Order).where(m.Order.customer_id == user.id)) == 1
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 0
    assert "NEW" in msg.answer.call_args.args[0]


async def test_offline_bot_gps_manual_address_and_cancel_navigation(seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await state.set_state("address")
    msg.location = SimpleNamespace(latitude=41.31, longitude=69.28)
    await handlers.on_message(msg, state, bot)
    assert (await state.get_data())["address"]["latitude"] == 41.31
    await state.set_state("address")
    msg.location = None
    msg.text = "Toshkent test | Landmark | Entrance | 1 | Development"
    await handlers.on_message(msg, state, bot)
    assert (await state.get_data())["address"]["landmark"] == "Landmark"
    msg.text = MENU.keyboard[-1][-1].text
    await handlers.on_message(msg, state, bot)
    assert await state.get_state() is None and await state.get_data() == {}
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.Address)) == 2


async def test_keyboard_keeps_callback_payloads_and_free_text():
    from app.bot.ui import normalize_menu_text
    keyboard = inline([[('O‘chirish', 'remove:item-id'), ('Tasdiqlash', 'confirm')]])
    remove, confirm = keyboard.inline_keyboard[0]
    assert remove.callback_data == 'remove:item-id' and remove.style == 'danger'
    assert confirm.callback_data == 'confirm' and confirm.style == 'success'
    assert normalize_menu_text('📍 Uyim | mo‘ljal') == '📍 Uyim | mo‘ljal'
    assert normalize_menu_text('Mening savatim') == 'Mening savatim'


async def test_offline_bot_receipt_upload_uses_shared_payment_service(seed, factory, monkeypatch):
    from app.bot.services import customer
    from app.modules import orders
    from app.modules import schemas as s
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    async with factory.begin() as db:
        user = await customer(db, 789123, "Receipt transport test")
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER"))
        setting.active, setting.recipient, setting.card_number = True, "Synthetic test", "0000000000000000"
        await db.flush()
        payload = s.Checkout(branch_id=seed["branch"], fulfillment="PICKUP", payment_method="CARD_TRANSFER", expected_total=35000, items=[s.CartItemIn(product_id=seed["product"], size="M")])
        order = await orders.checkout(db, user, payload, "offline-bot-receipt-key")
        payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
        pid = payment.id
    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await callback(msg, state, bot, "receipt:"+pid)
    assert await state.get_state() == "receipt"
    assert_clickable_phone(msg.answer.call_args)
    image = io.BytesIO()
    Image.new("RGB", (30, 30), "green").save(image, "PNG")
    payload_bytes = image.getvalue()
    async def download(file_id, destination):
        destination.write(payload_bytes)
    bot.download.side_effect = download
    msg.photo = [SimpleNamespace(file_id="offline-test-file", file_size=len(payload_bytes))]
    await handlers.on_message(msg, state, bot)
    async with factory() as db:
        assert (await db.get(m.Payment, pid)).status == "PENDING_VERIFICATION"
        assert await db.scalar(select(func.count()).select_from(m.Receipt).where(m.Receipt.payment_id == pid)) == 1
