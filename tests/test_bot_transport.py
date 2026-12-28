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
from app.bot.ui import MENU, inline, normalize_menu_text, product_emoji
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


def test_hot_dog_uses_hot_dog_emoji():
    assert product_emoji("Hot Dog") == "🌭"
    assert product_emoji("hot-dog") == "🌭"
    assert product_emoji("hotdog") == "🌭"
    assert product_emoji(" 🌭 Hot Dog ") == "🌭"


def test_order_menu_button_uses_general_order_label():
    button_text = MENU.keyboard[0][0].text
    assert button_text == "🛍️ Buyurtma ber"
    assert normalize_menu_text(button_text) == "Buyurtma ber"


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
    for data in ("branch:" + seed["branch"],):
        await callback(msg, state, bot, data)
    direct_markup = msg.answer.call_args.kwargs["reply_markup"]
    direct_callbacks = [b.callback_data for row in direct_markup.inline_keyboard for b in row]
    assert "product:" + seed["product"] in direct_callbacks
    assert not any(cb and cb.startswith("category:") for cb in direct_callbacks)
    await callback(msg, state, bot, "product:" + seed["product"])
    assert "Changed admin catalog" in msg.answer.call_args.args[0]
    for data in ("temp:HOT", "sugar:0", "add", "checkout", "fulfill:PICKUP", "pay:CASH", "confirm", "orderpage:0"):
        await callback(msg, state, bot, data)
        if data in {"confirm", "orderpage:0"}:
            assert_clickable_phone(msg.answer.call_args)
        if data == "confirm":
            success = msg.answer.call_args_list[-2]
            assert success.kwargs["parse_mode"] == "HTML"
            assert success.kwargs["reply_markup"] == MENU
            assert await state.get_state() is None
            assert await state.get_data() == {}
    async with factory() as db:
        user = await db.scalar(select(m.User).where(m.User.telegram_id == msg.from_user.id))
        assert user.phone == "+998000000001"
        assert await db.scalar(select(func.count()).select_from(m.Order).where(m.Order.customer_id == user.id)) == 1
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 0
    assert any("NEW" in call.args[0] for call in msg.answer.call_args_list)


async def test_hot_dog_bot_offers_bread_then_keeps_size_selection(seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    async with factory.begin() as db:
        product = await db.get(m.Product, seed["product"])
        product.name = "Hot Dog"
        product.flavors = ["Klassik"]
        product.temperatures = ["HOT"]
        product.sugar_levels = [0]
        category = await db.get(m.Category, product.category_id)
        category.name = "Fast Food"
        variants = (
            await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id))
        ).all()
        medium = next(variant for variant in variants if variant.size == "M")
        medium.price = 35000
        db.add_all([
            m.Variant(product_id=product.id, size="S", price=25000),
            m.Variant(product_id=product.id, size="L", price=45000),
        ])

    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await state.update_data(branch_id=seed["branch"])
    await callback(msg, state, bot, "product:" + seed["product"])
    assert "Non turini tanlang" in msg.answer.call_args.args[0]
    bread_buttons = msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
    assert [row[0].text for row in bread_buttons[:2]] == ["🥖 Non", "🥖 Baton"]

    await callback(msg, state, bot, "flavor:1")
    size_buttons = msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
    assert [row[0].text for row in size_buttons[:3]] == [
        "🌭 Kichik — 25 000 so‘m",
        "🌭 O‘rtacha — 35 000 so‘m",
        "🌭 Katta — 45 000 so‘m",
    ]
    assert "🌭 Hajmini tanlang:" in msg.answer.call_args.args[0]
    await callback(msg, state, bot, "size:L")
    summary = msg.answer.call_args.args[0]
    assert "Non turi: Baton" in summary
    assert "🌭 Hajm: Katta" in summary
    assert "45 000 so‘m" in summary
    await callback(msg, state, bot, "add")
    await callback(msg, state, bot, "cart")
    cart_text = msg.answer.call_args.args[0]
    assert "🌭" in cart_text
    assert "Katta" in cart_text
    assert "45 000 so‘m" in cart_text


async def test_offline_bot_gps_manual_address_and_cancel_navigation(seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await state.set_state("address")
    await state.update_data(branch_id=seed["branch"], fulfillment="DELIVERY")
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
    instruction_call = msg.answer.call_args
    assert "ONLAYN TO‘LOV" in instruction_call.args[0]
    assert "35 000 so‘m" in instruction_call.args[0]
    assert "Synthetic test" in instruction_call.args[0]
    copy_button = instruction_call.kwargs["reply_markup"].inline_keyboard[0][0]
    assert copy_button.copy_text.text == "0000000000000000"
    assert_clickable_phone(msg.answer.call_args_list[-2])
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
        assert await db.scalar(
            select(func.count()).select_from(m.Notification).where(
                m.Notification.order_id == order.id,
                m.Notification.user_id == user.id,
                m.Notification.event == "RECEIPT",
            )
        ) == 1


async def test_payment_choices_show_cash_and_configured_online_only(seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    async with factory.begin() as db:
        card = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER"))
        qr = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == "QR_TRANSFER"))
        card.active, card.recipient, card.card_number = True, "Synthetic owner", "8600000000000000"
        qr.active, qr.qr_path = True, "synthetic-qr.png"

    state, msg = context(), message()
    await handlers.payment_choices(msg, state)
    callbacks = [
        button.callback_data
        for row in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    labels = [
        button.text
        for row in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert callbacks.count("pay:CASH") == 1
    assert callbacks.count("pay:CARD_TRANSFER") == 1
    assert "💳 Onlayn to‘lov" in labels
    assert not any(callback == "pay:QR_TRANSFER" for callback in callbacks)


async def test_bot_direct_menu_order_emojis_navigation_and_all_products(seed, factory, tmp_path, monkeypatch):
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

    expected_menu = [
        ("milkshake", "🥛 Sutli kokteyl"),
        ("chocolate-milkshake", "🍫 Shokoladli kokteyl"),
        ("mojito", "🍹 Moxito"),
        ("americano", "☕ Amerikano"),
        ("latte", "☕ Latte"),
        ("cappuccino", "☕ Kapuchino"),
        ("iced-latte", "🧊 Ays latte"),
        ("espresso", "☕ Espresso"),
        ("medovik", "🍰 Medovik"),
        ("brownie", "🍫 Brauni"),
        ("croissant", "🥐 Kruasan"),
        ("pie", "🥧 Pirog"),
        ("baklava", "🍯 Paxlava"),
        ("choco-fruit", "🍓 Choco Fruit"),
        ("bardak-tea", "🫖 Bardak choy"),
        ("lemon-tea", "🍋 Limon choy"),
    ]

    # Hide seed fixture product and add a menu_visible=False product to verify visibility control.
    async with factory.begin() as db:
        hidden = m.Product(category_id=seed["category"], name="Hidden Secret", active=False, menu_visible=False, sort_order=99)
        db.add(hidden)
        packaged = list(
            (await db.scalars(select(m.Product).join(m.SeedRecord, m.SeedRecord.resource_id == m.Product.id).where(m.SeedRecord.key.like("real:product:%")))).all()
        )
        assert len(packaged) == 16
        fixture_product = await db.get(m.Product, seed["product"])
        assert fixture_product is not None
        fixture_product.active = False
        fixture_product.menu_visible = False
        await db.flush()
        hidden_id = hidden.id

    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await callback(msg, state, bot, "branch:" + seed["branch"])
    markup = msg.answer.call_args.kwargs["reply_markup"]

    # Category selection must be absent from the direct customer menu.
    all_buttons = [btn for row in markup.inline_keyboard for btn in row]
    assert not any(btn.callback_data and btn.callback_data.startswith(("category:", "categories", "page:")) for btn in all_buttons)

    product_rows = [row for row in markup.inline_keyboard if len(row) == 1 and row[0].callback_data and row[0].callback_data.startswith("product:")]
    assert len(product_rows) == 16
    assert all(row[0].style == "primary" for row in product_rows)
    assert [(row[0].callback_data, row[0].text) for row in product_rows] == [
        ("product:" + identity("real:product:" + slug), label) for slug, label in expected_menu
    ]
    assert "product:" + hidden_id not in [b.callback_data for b in all_buttons]

    confirmed_slugs = {
        "milkshake", "chocolate-milkshake", "mojito", "americano", "latte",
        "cappuccino", "iced-latte", "espresso", "medovik", "brownie",
        "croissant", "pie", "baklava", "choco-fruit", "lemon-tea",
    }
    tbd_slugs = {"bardak-tea"}

    # Open all 16 packaged products cleanly with empty STORAGE_PATH.
    for slug, _label in expected_menu:
        prod_cb = "product:" + identity("real:product:" + slug)
        msg.answer.reset_mock()
        msg.answer_photo.reset_mock()
        await callback(msg, state, bot, prod_cb)
        assert msg.answer_photo.called and not msg.answer.called, slug
        photo = msg.answer_photo.call_args.args[0]
        assert isinstance(photo, BufferedInputFile)
        with Image.open(io.BytesIO(photo.data)) as im:
            assert im.format == "JPEG"
        caption = msg.answer_photo.call_args.kwargs["caption"]
        prod_markup = msg.answer_photo.call_args.kwargs["reply_markup"]
        assert "Fayl topilmadi" not in caption
        prod_cbs = [b.callback_data for r in prod_markup.inline_keyboard for b in r]
        if slug in confirmed_slugs:
            assert "so‘m" in caption
            assert "stepback" in prod_cbs
            assert any(c in {"pickqty:1", "flavor:0", "temp:HOT", "temp:COLD", "size:S", "size:L", "size:M"} for c in prod_cbs), slug
        elif slug in tbd_slugs:
            assert "menu" in prod_cbs and "cart" in prod_cbs
            assert "Narxi tez orada belgilanadi" in caption
            assert not any(c and c.startswith(("size:", "temp:", "flavor:", "pickqty:", "add")) for c in prod_cbs), slug

    # Ordering unpriced Bardak tea must be blocked cleanly.
    blocked_id = identity("real:product:bardak-tea")
    await state.update_data(product_id=blocked_id)
    msg.answer.reset_mock()
    await callback(msg, state, bot, "add")
    assert any(w in msg.answer.call_args.args[0] for w in ("Narx", "faol emas"))
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 0

    # Hidden (menu_visible=False, active=False) products remain unavailable even if requested directly.
    await callback(msg, state, bot, "product:" + hidden_id)
    assert "Mahsulot faol emas" in msg.answer.call_args.args[0]

    # Back button ("menu") and legacy category callbacks return directly to the product list without errors or losing branch state.
    for nav_cb in ("menu", "categories", "category:" + seed["category"], "page:legacy:0"):
        msg.answer.reset_mock()
        await callback(msg, state, bot, nav_cb)
        nav_markup = msg.answer.call_args.kwargs["reply_markup"]
        nav_cbs = [b.callback_data for r in nav_markup.inline_keyboard for b in r]
        assert "product:" + identity("real:product:espresso") in nav_cbs
        assert (await state.get_data())["branch_id"] == seed["branch"]


async def test_bot_product_variants_no_variant_skip_quantity_and_order_totals(seed, factory, tmp_path, monkeypatch):
    storage = tmp_path / "variants-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage))
    monkeypatch.setattr(handlers, "SessionFactory", factory)

    await real.run(factory=factory)
    americano_id = identity("real:product:americano")
    latte_id = identity("real:product:latte")
    cappuccino_id = identity("real:product:cappuccino")
    iced_latte_id = identity("real:product:iced-latte")
    espresso_id = identity("real:product:espresso")
    mojito_id = identity("real:product:mojito")
    medovik_id = identity("real:product:medovik")

    async with factory.begin() as db:
        user = await handlers.customer(db, 789123, "Variant order user")
        user.phone = "+998901234567"

    state, bot, msg = context(), AsyncMock(spec=Bot), message()
    await callback(msg, state, bot, "branch:" + seed["branch"])

    def last_markup_and_text():
        if msg.answer.called:
            return msg.answer.call_args.kwargs["reply_markup"], msg.answer.call_args.args[0]
        return msg.answer_photo.call_args.kwargs["reply_markup"], msg.answer_photo.call_args.kwargs["caption"]

    # 1) Amerikano: Issiq / Sovuq -> Hajm (S/L) -> Shakar -> Xulosa / Miqdor -> Savat.
    msg.answer.reset_mock()
    msg.answer_photo.reset_mock()
    await callback(msg, state, bot, "product:" + americano_id)
    mk, txt = last_markup_and_text()
    assert "Kofeni qanday haroratda xohlaysiz" in txt
    temp_btns = [(b.text, b.callback_data) for r in mk.inline_keyboard for b in r if b.callback_data and b.callback_data.startswith("temp:")]
    assert temp_btns == [("🔥 Issiq", "temp:HOT"), ("🧊 Sovuq", "temp:COLD")]
    await callback(msg, state, bot, "temp:COLD")
    mk, txt = last_markup_and_text()
    assert "Hajmini tanlang" in txt
    await callback(msg, state, bot, "size:S")
    mk, txt = last_markup_and_text()
    assert "Shakar miqdorini tanlang" in txt
    await callback(msg, state, bot, "sugar:0")
    mk, txt = last_markup_and_text()
    assert "Miqdor: 1 dona" in txt and "Sovuq" in txt and "20 000 so‘m" in txt
    await callback(msg, state, bot, "pickqty:1")
    await callback(msg, state, bot, "pickqty:1")
    assert "3 dona" in msg.answer.call_args.args[0]
    await callback(msg, state, bot, "add")
    assert "Mahsulot savatga qo'shildi" in msg.answer.call_args.args[0]

    # 2) Latte, Kapuchino, Ays latte: Harorat (Issiq/Sovuq) -> Ta'm -> Hajm (S/L) -> Shakar -> Xulosa.
    for coffee_id, chosen_temp, expected_s_price in ((latte_id, "temp:HOT", "20 000 so‘m"), (cappuccino_id, "temp:COLD", "20 000 so‘m"), (iced_latte_id, "temp:COLD", "25 000 so‘m")):
        msg.answer.reset_mock()
        msg.answer_photo.reset_mock()
        await callback(msg, state, bot, "product:" + coffee_id)
        mk, txt = last_markup_and_text()
        assert "Kofeni qanday haroratda xohlaysiz" in txt
        temp_cbs = [b.callback_data for r in mk.inline_keyboard for b in r if b.callback_data and b.callback_data.startswith("temp:")]
        assert temp_cbs == ["temp:HOT", "temp:COLD"]
        await callback(msg, state, bot, chosen_temp)
        mk, _ = last_markup_and_text()
        flavor_btns = [b.text for r in mk.inline_keyboard for b in r if b.callback_data and b.callback_data.startswith("flavor:")]
        assert flavor_btns == ["☕ Klassik", "🍯 Karamel", "🌼 Vanil"]
        await callback(msg, state, bot, "flavor:1")
        assert "Hajmini tanlang" in msg.answer.call_args.args[0]
        await callback(msg, state, bot, "size:S")
        assert "Shakar miqdorini tanlang" in msg.answer.call_args.args[0]
        await callback(msg, state, bot, "sugar:2")
        summary_txt = msg.answer.call_args.args[0]
        assert "Karamel" in summary_txt and "O‘rtacha" in summary_txt and "1 dona" in summary_txt and expected_s_price in summary_txt

    # 3) Espresso: Harorat -> Klassik, Amerikana -> Hajm (S/L).
    msg.answer.reset_mock()
    msg.answer_photo.reset_mock()
    await callback(msg, state, bot, "product:" + espresso_id)
    await callback(msg, state, bot, "temp:HOT")
    mk, _ = last_markup_and_text()
    espresso_btns = [b.text for r in mk.inline_keyboard for b in r if b.callback_data and b.callback_data.startswith("flavor:")]
    assert espresso_btns == ["☕ Klassik", "☕ Amerikana"]

    # 4) Single-config non-coffee items (Moxito, Medovik) skip customization steps and open directly at summary.
    for no_var_id in (mojito_id, medovik_id):
        msg.answer.reset_mock()
        msg.answer_photo.reset_mock()
        await callback(msg, state, bot, "product:" + no_var_id)
        mk, txt = last_markup_and_text()
        cbs = [b.callback_data for r in mk.inline_keyboard for b in r]
        assert "Miqdor: 1 dona" in txt
        assert not any(c and c.startswith(("size:", "temp:", "flavor:", "sugar:")) for c in cbs)
        assert "pickqty:1" in cbs and "add" in cbs and "stepback" in cbs

    # Add 3 × Medovik @ 10 000 = 30 000 to existing cart (which has 3 × Amerikano S @ 20 000 = 60 000) -> subtotal 90 000 + once-per-order 10 000 = 100 000; free delivery.
    await callback(msg, state, bot, "pickqty:1")
    await callback(msg, state, bot, "pickqty:1")
    await callback(msg, state, bot, "add")

    # 5) Admin adds custom variants to Moxito -> Moxito picks them up dynamically from PostgreSQL.
    async with factory.begin() as db:
        mojito = await db.get(m.Product, mojito_id)
        assert mojito is not None
        mojito.flavors = ["Klassik", "Qulupnayli"]
    msg.answer.reset_mock()
    msg.answer_photo.reset_mock()
    await callback(msg, state, bot, "product:" + mojito_id)
    mk, _ = last_markup_and_text()
    assert [b.text for r in mk.inline_keyboard for b in r if b.callback_data and b.callback_data.startswith("flavor:")] == ["☕ Klassik", "☕ Qulupnayli"]

    # Checkout delivery verifies free delivery and single 10 000 order surcharge across multi-item cart.
    await callback(msg, state, bot, "checkout")
    await callback(msg, state, bot, "fulfill:DELIVERY")
    msg.text = "Toshkent, Amir Temur 1"
    await handlers.on_message(msg, state, bot)
    await callback(msg, state, bot, "pay:CASH")
    quote_msg = msg.answer.call_args.args[0]
    assert "90 000 so‘m" in quote_msg and "10 000 so‘m" in quote_msg and "BEPUL" in quote_msg and "100 000 so‘m" in quote_msg
    await callback(msg, state, bot, "confirm")
    async with factory() as db:
        order = await db.scalar(select(m.Order))
        assert order is not None
        assert (order.subtotal, order.delivery_fee, order.order_surcharge, order.total) == (90000, 0, 10000, 100000)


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
    assert any(btn.callback_data == "temp:HOT" for row in fallback_markup.inline_keyboard for btn in row)
    assert any("Product media unavailable" in rec.message and espresso_id in rec.message and "storage_file_missing_or_invalid" in rec.message for rec in caplog.records)

    # Ordering must proceed end-to-end despite missing media.
    for step in ("temp:HOT", "flavor:0", "size:S", "sugar:0", "add", "checkout", "fulfill:PICKUP", "pay:CASH", "confirm"):
        await callback(msg, state, bot, step)
    assert "BUYURTMANGIZ QABUL QILINDI!" in msg.answer.call_args_list[-2].args[0]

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
    await callback(msg, state, bot, "temp:COLD")
    await callback(msg, state, bot, "flavor:2")
    await callback(msg, state, bot, "size:L")
    assert "Shakar miqdorini tanlang" in msg.answer.call_args.args[0]
    await callback(msg, state, bot, "sugar:0")
    assert "Vanil" in msg.answer.call_args.args[0] and "1 dona" in msg.answer.call_args.args[0]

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
            s.Checkout(branch_id=seed["branch"], fulfillment="PICKUP", payment_method="QR_TRANSFER", expected_total=30000, items=[s.CartItemIn(product_id=espresso_id, size="S")]),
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

