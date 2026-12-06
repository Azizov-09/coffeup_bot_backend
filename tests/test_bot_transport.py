import io
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import SendPhoto
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from PIL import Image
from sqlalchemy import func, select

from app.bot import admin as bot_admin
from app.bot import handlers
from app.bot.ui import MENU, inline
from app.core.business import DEFAULT_CONTACT_PHONE, display_contact_phone
from app.db import models as m
from app.modules import catalog, files, orders
from app.modules import schemas as s
from app.seeders import real
from app.seeders.base import identity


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


async def test_bot_all_categories_and_products_open_with_empty_storage_and_order_continues(seed, factory, tmp_path, monkeypatch):
    storage = tmp_path / "empty-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage))
    monkeypatch.setattr(handlers, "SessionFactory", factory)

    await real.run(factory=factory)
    for path in storage.glob("*.webp"):
        path.unlink()
    assert not list(storage.iterdir())

    async with factory.begin() as db:
        # Activate and price all 16 packaged products across all 6 categories to verify the full catalog in bot.
        packaged = list(
            (await db.scalars(select(m.Product).join(m.SeedRecord, m.SeedRecord.resource_id == m.Product.id).where(m.SeedRecord.key.like("real:product:%")))).all()
        )
        assert len(packaged) == 16
        for product in packaged:
            product.active = True
            has_variant = await db.scalar(select(m.Variant).where(m.Variant.product_id == product.id))
            if has_variant is None:
                db.add(m.Variant(product_id=product.id, size="M", price=22000))
        categories = list(
            (await db.scalars(select(m.Category).join(m.SeedRecord, m.SeedRecord.resource_id == m.Category.id).where(m.SeedRecord.key.like("real:category:%")))).all()
        )
        assert len(categories) == 6

    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await callback(msg, state, bot, "branch:" + seed["branch"])
    category_buttons = [btn.callback_data for row in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard for btn in row if btn.callback_data and btn.callback_data.startswith("category:")]
    real_cat_cbs = {f"category:{c.id}" for c in categories}
    assert real_cat_cbs.issubset(set(category_buttons))

    packaged_ids = {p.id for p in packaged}
    seen_product_ids: set[str] = set()
    for cat_cb in category_buttons:
        await callback(msg, state, bot, cat_cb)
        prod_buttons = [btn.callback_data for row in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard for btn in row if btn.callback_data and btn.callback_data.startswith("product:")]
        assert prod_buttons, cat_cb
        for prod_cb in prod_buttons:
            prod_id = prod_cb.split(":", 1)[1]
            seen_product_ids.add(prod_id)
            msg.answer.reset_mock()
            msg.answer_photo.reset_mock()
            await callback(msg, state, bot, prod_cb)
            if prod_id in packaged_ids:
                assert msg.answer_photo.called, prod_cb
                assert not msg.answer.called, prod_cb
                photo = msg.answer_photo.call_args.args[0]
                assert isinstance(photo, BufferedInputFile)
                with Image.open(io.BytesIO(photo.data)) as im:
                    assert im.format == "JPEG"
                body_text = msg.answer_photo.call_args.kwargs["caption"]
                markup = msg.answer_photo.call_args.kwargs["reply_markup"]
            else:
                assert not msg.answer_photo.called and msg.answer.called, prod_cb
                body_text = msg.answer.call_args.args[0]
                markup = msg.answer.call_args.kwargs["reply_markup"]
            assert "Fayl topilmadi" not in body_text
            assert "so‘m" in body_text and "Porsiya" in body_text
            assert any(btn.callback_data and btn.callback_data.startswith("size:") for row in markup.inline_keyboard for btn in row)

    assert packaged_ids.issubset(seen_product_ids)

    # Verify ordering continues seamlessly from Espresso after opening it.
    espresso_id = identity("real:product:espresso")
    await callback(msg, state, bot, "product:" + espresso_id)
    for step in ("size:M", "temp:HOT", "flavor:0", "sugar:0", "add"):
        await callback(msg, state, bot, step)
    assert "savatingizga qo‘shildi" in msg.answer.call_args.args[0]


async def test_bot_product_detail_fallback_logs_and_orders_on_missing_or_rejected_media(seed, factory, tmp_path, monkeypatch, caplog):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage))
    monkeypatch.setattr(handlers, "SessionFactory", factory)

    await real.run(factory=factory)
    espresso_id = identity("real:product:espresso")
    iced_latte_id = identity("real:product:iced-latte")

    async with factory.begin() as db:
        espresso = await db.get(m.Product, espresso_id)
        assert espresso is not None
        espresso.image_path = "a" * 48 + ".png"  # Missing custom upload on storage.
        user = await handlers.customer(db, 789123, "Fallback order user")
        user.phone = "+998901234567"
        latte = await db.get(m.Product, iced_latte_id)
        assert latte is not None
        espresso_desc, latte_desc = espresso.description, latte.description

    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    with caplog.at_level(logging.WARNING):
        await callback(msg, state, bot, "branch:" + seed["branch"])
        msg.answer.reset_mock()
        msg.answer_photo.reset_mock()
        await callback(msg, state, bot, "product:" + espresso_id)

    assert not msg.answer_photo.called
    assert msg.answer.called
    fallback_text = msg.answer.call_args.args[0]
    assert "Fayl topilmadi" not in fallback_text
    assert "Espresso" in fallback_text and "20 000 so‘m" in fallback_text and espresso_desc in fallback_text
    fallback_markup = msg.answer.call_args.kwargs["reply_markup"]
    assert any(btn.callback_data == "size:M" for row in fallback_markup.inline_keyboard for btn in row)
    assert any("Product media unavailable" in rec.message and espresso_id in rec.message and "storage_file_missing_or_invalid" in rec.message for rec in caplog.records)

    # Ordering must proceed end-to-end despite missing media.
    for step in ("size:M", "temp:HOT", "flavor:0", "sugar:0", "add", "checkout", "fulfill:PICKUP", "pay:CASH", "confirm"):
        await callback(msg, state, bot, step)
    assert "Buyurtma qabul qilindi" in msg.answer.call_args.args[0]

    # Telegram Bot API error during sendPhoto must log and fall back to text without breaking ordering.
    caplog.clear()
    msg.answer.reset_mock()
    msg.answer_photo.reset_mock()
    msg.answer_photo.side_effect = TelegramBadRequest(method=SendPhoto(chat_id=1, photo="x"), message="Bad Request: IMAGE_PROCESS_FAILED")
    with caplog.at_level(logging.WARNING):
        await callback(msg, state, bot, "product:" + iced_latte_id)
    assert msg.answer_photo.called and msg.answer.called
    api_fallback = msg.answer.call_args.args[0]
    assert "Fayl topilmadi" not in api_fallback
    assert "Ays latte" in api_fallback and "25 000 so‘m" in api_fallback and latte_desc in api_fallback
    assert any("Telegram product photo failed; falling back to text" in rec.message and iced_latte_id in rec.message for rec in caplog.records)
    await callback(msg, state, bot, "size:M")
    assert "Issiq yoki" in msg.answer.call_args.args[0]

    # Missing payment QR file must not abort checkout payment instructions.
    async with factory.begin() as db:
        customer_user = await db.scalar(select(m.User).where(m.User.telegram_id == 789123))
        assert customer_user is not None
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "QR_TRANSFER"))
        assert setting is not None
        setting.active, setting.qr_path = True, "missing-qr.png"
        order = await orders.checkout(
            db,
            customer_user,
            s.Checkout(branch_id=seed["branch"], fulfillment="PICKUP", payment_method="QR_TRANSFER", expected_total=30000, items=[s.CartItemIn(product_id=espresso_id, size="M")]),
            "bot-missing-qr-fallback",
        )
        payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
        assert payment is not None
        pid = payment.id
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await callback(msg, state, bot, "receipt:" + pid)
    assert await state.get_state() == "receipt"
    assert not msg.answer_document.called
    assert any("Payment QR file unavailable" in rec.message and pid in rec.message for rec in caplog.records)


async def test_bot_admin_product_detail_uses_packaged_fallback_and_handles_missing_photo(seed, factory, tmp_path, monkeypatch, caplog):
    storage = tmp_path / "admin-empty-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage))
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)

    await real.run(factory=factory)
    for path in storage.glob("*.webp"):
        path.unlink()
    espresso_id = identity("real:product:espresso")

    async with factory.begin() as db:
        admin_user = await db.get(m.User, seed["admin"])
        assert admin_user is not None
        admin_user.telegram_id = 5098008350

    msg = message(telegram_id=5098008350)
    msg.chat.id = 5098008350
    msg.edit_text = AsyncMock()
    state, bot = context(), AsyncMock(spec=Bot)

    query = MagicMock(spec=CallbackQuery)
    query.message, query.from_user, query.data, query.id = msg, msg.from_user, "a:product:" + espresso_id, "admin-cb-1"
    query.answer = AsyncMock()
    await bot_admin.on_callback(query, state, bot)
    assert not query.answer.call_args.kwargs.get("show_alert")
    assert msg.answer_photo.called
    rendered_msg = msg.edit_text if msg.edit_text.called else msg.answer
    assert "Espresso" in rendered_msg.call_args.args[0]

    # Missing custom admin photo must log cause and keep admin card functional instead of showing "Fayl topilmadi".
    async with factory.begin() as db:
        espresso = await db.get(m.Product, espresso_id)
        assert espresso is not None
        espresso.image_path = "b" * 48 + ".png"

    msg.answer_photo.reset_mock()
    query.answer.reset_mock()
    with caplog.at_level(logging.WARNING):
        await bot_admin.on_callback(query, state, bot)
    assert not query.answer.call_args.kwargs.get("show_alert")
    assert not msg.answer_photo.called
    assert any("Product media unavailable" in rec.message and espresso_id in rec.message for rec in caplog.records)

