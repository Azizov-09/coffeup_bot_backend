import hashlib
import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import CallbackQuery, MessageOriginUser
from aiogram.types import User as TgUser
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.bot import admin as bot_admin
from app.bot import handlers
from app.bot.ui import html_pages, send_styled
from app.bot.worker import deliver_one
from app.core.config import Settings, settings
from app.core.errors import DomainError
from app.db import models as m
from app.modules import files, orders, telegram_admin
from app.seeders import real
from app.seeders.base import identity
from tests.conftest import checkout_data, create_order, login
from tests.test_bot_transport import context, message


async def test_payment_settings_patch_method_specific_fields_and_persist(client, seed, factory, monkeypatch):
    await login(client, "admin")
    async with factory() as db:
        settings_by_method = {
            setting.method: (setting.id, setting.version)
            for setting in (await db.scalars(select(m.PaymentSetting))).all()
        }

    cash_id, cash_version = settings_by_method["CASH"]
    card_id, card_version = settings_by_method["CARD_TRANSFER"]
    qr_id, qr_version = settings_by_method["QR_TRANSFER"]

    invalid_card = await client.patch(
        f"/api/v1/payment-settings/{card_id}",
        json={"version": card_version, "active": True, "card_number": "8600000000000000"},
    )
    assert invalid_card.status_code == 400
    assert invalid_card.json()["code"] == "CARD_RECIPIENT_REQUIRED"

    cash = await client.patch(
        f"/api/v1/payment-settings/{cash_id}",
        json={"version": cash_version, "active": True},
    )
    assert cash.status_code == 200, cash.text
    assert cash.json()["active"] is True
    assert cash.json()["recipient"] == ""

    card = await client.patch(
        f"/api/v1/payment-settings/{card_id}",
        json={
            "version": card_version,
            "active": True,
            "recipient": "Test Card Recipient",
            "card_number": "8600000000000000",
        },
    )
    assert card.status_code == 200, card.text
    assert card.json()["recipient"] == "Test Card Recipient"
    assert card.json()["card_number"] == "8600000000000000"
    disabled_card = await client.patch(
        f"/api/v1/payment-settings/{card_id}",
        json={"version": card.json()["version"], "active": False},
    )
    assert disabled_card.status_code == 200, disabled_card.text
    reenabled_card = await client.patch(
        f"/api/v1/payment-settings/{card_id}",
        json={"version": disabled_card.json()["version"], "active": True},
    )
    assert reenabled_card.status_code == 200, reenabled_card.text
    assert reenabled_card.json()["recipient"] == "Test Card Recipient"
    assert reenabled_card.json()["card_number"] == "8600000000000000"

    rejected_qr_activation = await client.patch(
        f"/api/v1/payment-settings/{qr_id}",
        json={"version": qr_version, "active": True},
    )
    assert rejected_qr_activation.status_code == 400
    assert rejected_qr_activation.json()["code"] == "QR_REQUIRED"
    qr = await client.patch(
        f"/api/v1/payment-settings/{qr_id}",
        json={"version": qr_version, "active": False},
    )
    assert qr.status_code == 200, qr.text
    assert qr.json()["active"] is False

    refreshed = await client.get("/api/v1/payment-settings")
    assert refreshed.status_code == 200, refreshed.text
    persisted = {setting["method"]: setting for setting in refreshed.json()}
    assert persisted["CASH"]["active"] is True
    assert persisted["CARD_TRANSFER"]["active"] is True
    assert persisted["CARD_TRANSFER"]["recipient"] == "Test Card Recipient"
    assert persisted["CARD_TRANSFER"]["card_number"] == "8600000000000000"
    assert persisted["QR_TRANSFER"]["active"] is False
    assert persisted["QR_TRANSFER"]["qr_url"] is None

    monkeypatch.setattr(handlers, "SessionFactory", factory)
    bot_message = message()
    await handlers.payment_choices(bot_message, context())
    labels = [
        button.text
        for row in bot_message.answer.call_args.kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert "💳 Onlayn to‘lov" in labels


async def test_admin_style_fallback_preserves_actions_and_unrelated_errors():
    markup = bot_admin.keyboard([[('Tasdiqlash', 'yes'), ('Bekor qilish', 'cancel:order:1')]])
    send = AsyncMock(side_effect=[TelegramBadRequest(method=SendMessage(chat_id=1, text='test'), message='unsupported style field'), SimpleNamespace(message_id=123)])
    await send_styled(send, 1, 'Test', reply_markup=markup)
    plain = send.call_args.kwargs['reply_markup']
    assert [b.callback_data for b in plain.inline_keyboard[0]] == ['a:yes', 'a:cancel:order:1']
    assert all(b.style is None for b in plain.inline_keyboard[0])
    send.side_effect = TelegramBadRequest(method=SendMessage(chat_id=1, text='test'), message='chat not found')
    with pytest.raises(TelegramBadRequest):
        await send_styled(send, 1, 'Test', reply_markup=markup)


def test_long_admin_html_is_complete_and_balanced():
    from html import unescape
    text = '<b>' + ('&lt;Mijoz&gt; &amp; ☕\n' * 900) + '</b>'
    pages = html_pages(text)
    assert len(pages) > 1 and all(len(p) <= 3900 for p in pages)
    assert all(p.startswith('<b>') and p.endswith('</b>') for p in pages)
    assert ''.join(unescape(p.removeprefix('<b>').removesuffix('</b>')) for p in pages) == unescape(text[3:-4])


@pytest.mark.parametrize("fulfillment", ["PICKUP", "DELIVERY"])
@pytest.mark.parametrize("method", ["CASH", "CARD_TRANSFER", "QR_TRANSFER"])
async def test_fee_once_for_all_payments_and_quantities(client, seed, factory, fulfillment, method):
    async with factory.begin() as db:
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == method))
        setting.active, setting.recipient, setting.card_number, setting.qr_path = (
            True,
            "Synthetic payment recipient",
            "8600000000000000",
            "test-qr.png",
        )
        branch = await db.get(m.Branch, seed['branch'])
        branch.delivery_fee = 99999  # Legacy branch fees must never reach customer totals.
    await login(client, 'customer')
    body = checkout_data(seed, method=method, fulfillment=fulfillment)
    body['items'][0]['quantity'] = 3
    quote = (await client.post('/api/v1/orders/quote', json=body)).json()
    assert (quote['subtotal'], quote['order_surcharge'], quote['delivery_fee'], quote['total']) == (75000, 10000, 0, 85000)
    body['expected_total'] = quote['total']
    for _ in range(2):
        response = await client.post('/api/v1/orders', json=body, headers={'Idempotency-Key': 'one-surcharge-order'})
        assert response.status_code == 200, response.text
        order = response.json()
        assert order['total'] == 85000 and order['order_surcharge'] == 10000
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.Order)) == 1
        payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order['id']))
        assert payment.amount == 85000
        assert (await db.scalar(select(m.OrderItem))).unit_price == 25000
        with pytest.raises(IntegrityError):
            await db.execute(update(m.Order).where(m.Order.id == order['id']).values(order_surcharge=20000, total=95000))
        await db.rollback()


async def test_real_catalog_dry_run_repeat_edits_and_draft_safety(client, seed, factory):
    report = await real.run(factory=factory, dry_run=True)
    assert report['products_created'] == 16 and report['categories_created'] == 6
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.Product)) == 1
    report = await real.run(factory=factory)
    assert report['active_products'] == 15 and report['draft_products'] == 1
    assert report['price_confirmation_required'] == ['bardak-tea']
    async with factory.begin() as db:
        variant = await db.scalar(select(m.Variant).where(m.Variant.product_id == identity('real:product:iced-latte'), m.Variant.size == 'S'))
        assert variant is not None and variant.price == 25000
        variant.price = 27000
    report = await real.run(factory=factory)
    assert report['products_created'] == 0 and report['products_skipped'] == 16
    async with factory() as db:
        assert (await db.scalar(select(m.Variant).where(m.Variant.product_id == identity('real:product:iced-latte'), m.Variant.size == 'S'))).price == 27000
    await login(client, 'admin')
    archived = (await client.get('/api/v1/products', params={'status': 'archived', 'page_size': 100})).json()
    assert archived['total'] == 1
    draft = next(p for p in archived['items'] if p['name'] == 'Bardak choy')
    assert draft['variants'] == [] and not draft['active']
    await login(client, 'customer')
    body = checkout_data(seed)
    body['items'][0].update(product_id=draft['id'], size='M')
    assert (await client.post('/api/v1/orders/quote', json=body)).status_code == 400
    body['items'][0].update(product_id=identity('real:product:iced-latte'), size='S', temperature='COLD', flavor='Vanil')
    quote = await client.post('/api/v1/orders/quote', json=body)
    assert quote.status_code == 200, quote.text
    assert quote.json()['total'] == 37000
    assert quote.json()['items'][0]['flavor'] == 'Vanil'
    body['items'][0]['flavor'] = 'Invented'
    assert (await client.post('/api/v1/orders/quote', json=body)).status_code == 400


async def test_real_catalog_production_flag_and_safe_archive(seed, factory, monkeypatch):
    storage_path = settings().storage_path
    monkeypatch.setattr(real, 'settings', lambda: SimpleNamespace(environment='production', storage_path=storage_path))
    with pytest.raises(DomainError, match='allow-production'):
        await real.run(factory=factory)
    with pytest.raises(DomainError):
        await real.run(factory=factory, allow_production=True, archive_demo=True)
    monkeypatch.setattr(real, 'settings', lambda: SimpleNamespace(environment='test', storage_path=storage_path))
    async with factory.begin() as db:
        legacy_demo = m.Product(name='Legacy Demo Ice Latte', category_id=seed['category'], active=True)
        db.add(legacy_demo)
        await db.flush()
        legacy_demo_id = legacy_demo.id
        db.add(m.SeedRecord(key='product:ice-latte', resource_id=legacy_demo_id))
    dry_report = await real.run(factory=factory, dry_run=True, archive_demo=True)
    assert dry_report['archived_demo'] == 1
    async with factory() as db:
        assert (await db.get(m.Product, legacy_demo_id)).active  # Dry-run rolls back archival cleanly.
    applied = await real.run(factory=factory, archive_demo=True)
    assert applied['archived_demo'] == 1
    async with factory() as db:
        assert not (await db.get(m.Product, legacy_demo_id)).active
        assert (await db.get(m.Product, seed['product'])).active  # Name alone never identifies demo data.


async def test_admin_link_is_hashed_single_use_expires_and_revokes(seed, factory):
    async with factory.begin() as db:
        token = await telegram_admin.issue(db, 'admin')
        await db.flush()
        link = await db.scalar(select(m.AdminLink))
        assert link.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in link.token_hash
        assert m.now() + timedelta(minutes=19) < link.expires_at <= m.now() + timedelta(minutes=20)
    async with factory.begin() as db:
        actor = await telegram_admin.redeem(db, token, 12345678)
        assert actor.id == seed['admin']
        assert (await telegram_admin.principal(db, 12345678)).role == 'ADMIN'
        original_telegram_id = actor.telegram_id
        replacement_token = await telegram_admin.issue(db, 'admin')
        with pytest.raises(DomainError) as already_linked:
            await telegram_admin.redeem(db, replacement_token, 87654321)
        assert already_linked.value.code == 'ALREADY_LINKED'
        assert actor.telegram_id == original_telegram_id
    async with factory.begin() as db:
        with pytest.raises(DomainError):
            await telegram_admin.redeem(db, token, 87654321)
    async with factory.begin() as db:
        await telegram_admin.unlink(db, 'admin')
        with pytest.raises(DomainError):
            await telegram_admin.principal(db, 12345678)
        token = await telegram_admin.issue(db, 'admin')
        await db.flush()
        link = await db.scalar(select(m.AdminLink).where(m.AdminLink.used.is_(False)))
        link.expires_at = m.now()-timedelta(seconds=1)
    async with factory.begin() as db:
        with pytest.raises(DomainError):
            await telegram_admin.redeem(db, token, 12345678)


async def test_admin_bot_permissions_real_dashboard_and_action_confirmation(client, seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, 'SessionFactory', factory)
    await login(client, 'customer')
    order = await create_order(client, seed)
    msg, state, bot = message('/admin'), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text = AsyncMock()
    await bot_admin.on_message(msg, state, bot)
    assert 'ruxsati' in msg.answer.call_args.args[0]
    async with factory.begin() as db:
        token = await telegram_admin.issue(db, 'admin')
        await telegram_admin.redeem(db, token, msg.from_user.id)
    msg.text = '/start'
    await bot_admin.on_message(msg, state, bot)
    assert 'COFFEEUP | ADMIN' in msg.answer.call_args.args[0]
    async def click(data):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = msg, msg.from_user, 'a:'+data, 'test-callback-id'
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, state, bot)
        return query
    for data in ('home', 'list:NEW:0', 'payments:0', 'products:0', 'customers:0', 'stats:today', 'support:0', 'settings', 'product:'+seed['product'], 'order:'+order['id']):
        query = await click(data)
        assert not query.answer.call_args.kwargs.get('show_alert'), data
    await click(f"accept:{order['id']}:1")
    async with factory() as db:
        assert (await db.get(m.Order, order['id'])).status == 'NEW'
    await click('yes')
    async with factory() as db:
        assert (await db.get(m.Order, order['id'])).status == 'ACCEPTED'
    async with factory.begin() as db:
        actor = await db.get(m.User, seed['admin'])
        actor.active = False
    query = await click('home')
    assert query.answer.call_args.kwargs['show_alert']


async def test_admin_can_issue_telegram_link_for_existing_web_admin(seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)
    msg, state, bot = message("/admin"), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text = AsyncMock()
    bot.get_me.return_value = SimpleNamespace(username="coffeeupuz_bot")
    async with factory.begin() as db:
        target = m.User(
            name="Second Administrator",
            login="second_admin",
            password_hash="synthetic-test-hash",
            role="ADMIN",
        )
        db.add(target)
        await db.flush()
        target_id = target.id
        token = await telegram_admin.issue(db, "admin")
        await telegram_admin.redeem(db, token, msg.from_user.id)

    async def click(data):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = msg, msg.from_user, "a:" + data, "admin-link-test"
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, state, bot)
        return query

    await click("linkadmin")
    assert await state.get_state() == "admin_link_search"
    msg.text = "Second"
    await bot_admin.on_message(msg, state, bot)
    candidate_buttons = [
        button
        for row in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    invite_button = next(button for button in candidate_buttons if button.callback_data == "a:admininvite:" + target_id)
    assert "Second Administrator" in invite_button.text

    msg.edit_text.reset_mock()
    result = await click("admininvite:" + target_id)
    assert not result.answer.call_args.kwargs.get("show_alert")
    invite_text = msg.edit_text.call_args.args[0]
    assert "20 daqiqada eskiradi" in invite_text
    assert "https://t.me/coffeeupuz_bot?start=admin_" in invite_text
    invite_token = invite_text.rsplit("start=admin_", 1)[1]
    async with factory.begin() as db:
        linked = await telegram_admin.redeem(db, invite_token, 99887766, "new_admin")
        assert linked.id == target_id
        assert linked.telegram_id == 99887766


async def test_admin_bot_can_add_invite_and_detach_telegram_admins(seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)
    msg, state, bot = message("/admin"), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text = AsyncMock()
    bot.get_me.return_value = SimpleNamespace(username="coffeeupuz_bot")

    async with factory.begin() as db:
        # An existing customer already started the bot with this telegram_id; adding as admin must detach cleanly without mutating customer row.
        existing_cust = await db.get(m.User, seed["customer"])
        assert existing_cust is not None
        existing_cust.telegram_id = 444555666
        existing_cust.name = "Sardorbek Mijoz"
        existing_cust.telegram_username = "@sardor_customer"
        second_cust = await db.get(m.User, seed["customer2"])
        assert second_cust is not None
        second_cust.telegram_id = 555666777
        second_cust.telegram_username = "@known_user"
        barista = await db.scalar(select(m.User).where(m.User.role == "BARISTA"))
        assert barista is not None
        barista.telegram_id = 333222111
        token = await telegram_admin.issue(db, "admin")
        await telegram_admin.redeem(db, token, msg.from_user.id)

    async def click(data, caller=msg, caller_state=state):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = caller, caller.from_user, "a:" + data, "admin-mgmt-test"
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, caller_state, bot)
        return query

    # 1) Unknown usernames cannot be resolved; a username the bot has seen can be used.
    await click("addadmin")
    await click("addadmin_id")
    assert await state.get_state() == "admin_add_id"
    msg.text = "@some_username"
    await bot_admin.on_message(msg, state, bot)
    assert "botga hali tanish emas" in msg.answer.call_args.args[0]
    assert await state.get_state() == "admin_add_id"

    msg.text = "@known_user User orqali"
    await bot_admin.on_message(msg, state, bot)
    assert "username orqali admin qo‘shildi" in msg.answer.call_args.args[0]
    assert await state.get_state() is None

    async with factory() as db:
        username_admin = await db.scalar(
            select(m.User).where(m.User.telegram_id == 555666777, m.User.role == "ADMIN")
        )
        assert username_admin is not None and username_admin.name == "User orqali"

    # 2) Adding by numeric Telegram ID + name works immediately and preserves customer row.
    await click("addadmin_id")
    msg.text = "444555666 Sardor Admin"
    await bot_admin.on_message(msg, state, bot)
    assert "Yangi admin qo‘shildi" in msg.answer.call_args.args[0]
    assert await state.get_state() is None

    async with factory() as db:
        new_adm = await db.scalar(select(m.User).where(m.User.telegram_id == 444555666, m.User.role == "ADMIN"))
        assert new_adm is not None and new_adm.name == "Sardor Admin" and new_adm.login is None
        same_cust = await db.get(m.User, seed["customer"])
        assert same_cust is not None and same_cust.role == "CUSTOMER" and same_cust.telegram_id is None

    # Newly added admin can immediately use /admin and unlink safely even with login=None.
    second_msg, second_state = message("/admin", telegram_id=444555666), context()
    second_msg.chat.id = 444555666
    second_msg.edit_text = AsyncMock()
    await bot_admin.on_message(second_msg, second_state, bot)
    assert "COFFEEUP | ADMIN" in second_msg.answer.call_args.args[0]
    await click("unlink", caller=second_msg, caller_state=second_state)
    await click("yes", caller=second_msg, caller_state=second_state)
    async with factory() as db:
        assert await db.scalar(select(m.User).where(m.User.telegram_id == 444555666)) is None

    # 3) Shared contact and forwarded user message add admins via their verified Telegram ID.
    await click("addadmin_id")
    msg.text = ""
    msg.contact = SimpleNamespace(user_id=777888999, first_name="Kamol", last_name="Boss")
    await bot_admin.on_message(msg, state, bot)
    assert "Kamol Boss" in msg.answer.call_args.args[0]
    msg.contact = None

    await click("addadmin_id")
    msg.forward_origin = MessageOriginUser(
        date=datetime.now(UTC),
        sender_user=TgUser(id=666777888, is_bot=False, first_name="Forward", last_name="Admin", username="fwd_boss"),
    )
    await bot_admin.on_message(msg, state, bot)
    assert "Forward Admin" in msg.answer.call_args.args[0]
    assert "@fwd_boss" in msg.answer.call_args.args[0]
    msg.forward_origin = None

    # 4) Quick invite link works without pre-existing web admin account.
    await click("addadmin_link")
    msg.text = "Havola Admin"
    await bot_admin.on_message(msg, state, bot)
    invite_msg = msg.answer.call_args.args[0]
    assert "https://t.me/coffeeupuz_bot?start=admin_" in invite_msg
    token_str = invite_msg.rsplit("start=admin_", 1)[1].strip()

    invitee_msg = message("/start admin_" + token_str, telegram_id=112233445)
    invitee_msg.chat.id = 112233445
    invitee_msg.from_user.username = "havola_boss"
    await bot_admin.on_message(invitee_msg, context(), bot)
    assert "COFFEEUP | ADMIN" in invitee_msg.answer.call_args.args[0]

    # 5) Admin cannot hijack BARISTA telegram_id or detach themselves, but can detach other admins.
    await click("addadmin_id")
    msg.text = "333222111"
    await bot_admin.on_message(msg, state, bot)
    assert "boshqa xodimga ulangan" in msg.answer.call_args.args[0]
    await state.clear()

    await click("admins:0")
    admin_cbs = [b.callback_data for r in msg.edit_text.call_args.kwargs["reply_markup"].inline_keyboard for b in r if b.callback_data]
    assert any(value and value.startswith("a:adminview:") for value in admin_cbs)
    self_detach = await click(f"admindetach:{seed['admin']}:1")
    assert self_detach.answer.call_args.kwargs["show_alert"]

    async with factory() as db:
        kamol = await db.scalar(select(m.User).where(m.User.telegram_id == 777888999))
        assert kamol is not None
        kamol_id, kamol_ver = kamol.id, kamol.version
    await click(f"admindetach:{kamol_id}:{kamol_ver}")
    await click("yes")
    async with factory() as db:
        removed = await db.get(m.User, kamol_id)
        assert removed is not None and removed.telegram_id is None and removed.active is False


async def test_customer_bot_remembers_telegram_username(seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)
    from app.bot import handlers

    monkeypatch.setattr(handlers, "SessionFactory", factory)
    customer_message, customer_state = message("/start", telegram_id=887766554), context()
    customer_message.chat.id = customer_message.from_user.id
    customer_message.from_user.username = "known_customer"
    customer_message.answer = AsyncMock()
    await handlers.on_message(customer_message, customer_state, AsyncMock(spec=Bot))

    async with factory() as db:
        user = await db.scalar(select(m.User).where(m.User.telegram_id == 887766554))
        assert user is not None and user.telegram_username == "@known_customer"


async def test_legacy_order_keeps_zero_surcharge(client, seed, factory):
    async with factory.begin() as db:
        legacy = m.Order(number='LEGACY-ORDER', customer_id=seed['customer'], branch_id=seed['branch'], fulfillment='PICKUP', subtotal=25000, delivery_fee=0, total=25000, idempotency_key='legacy-order', request_hash='0'*64)
        db.add(legacy)
        await db.flush()
        legacy_id = legacy.id
    await login(client, 'admin')
    order = (await client.get('/api/v1/orders/'+legacy_id)).json()
    assert order['total'] == 25000 and order['order_surcharge'] == 0


async def test_quote_multiple_lines_addons_discounts_and_historical_prices(client, seed, factory):
    async with factory.begin() as db:
        addon = m.ProductOption(name='Synthetic syrup', kind='SYRUP', price=3000, product_ids=[seed['product']])
        db.add(addon)
        db.add(m.Promo(code='TEN', kind='PERCENT', value=10, expires_at=m.now()+timedelta(days=1)))
        (await db.get(m.User, seed['customer'])).bonus_balance = 5000
        await db.flush()
        addon_id = addon.id
    await login(client, 'customer')
    body = checkout_data(seed, fulfillment='DELIVERY')
    second = dict(body['items'][0])
    body['items'][0].update(quantity=2, option_ids=[addon_id])
    body['items'].append(second)
    body.update(promo_code='TEN', bonus_spend=5000)
    quoted = await client.post('/api/v1/orders/quote', json=body)
    assert quoted.status_code == 200, quoted.text
    quote = quoted.json()
    assert (quote['subtotal'], quote['discount'], quote['bonus_spent'], quote['total']) == (81000, 8100, 5000, 77900)
    assert quote['order_surcharge'] == 10000 and quote['delivery_fee'] == 0
    body['expected_total'] = 67900  # Attempt to omit the per-order surcharge.
    assert (await client.post('/api/v1/orders', json=body, headers={'Idempotency-Key': 'multi-line-fee'})).status_code == 409
    body['expected_total'] = quote['total']
    created = await client.post('/api/v1/orders', json=body, headers={'Idempotency-Key': 'multi-line-fee'})
    assert created.status_code == 200, created.text
    original = created.json()
    async with factory.begin() as db:
        (await db.scalar(select(m.Variant).where(m.Variant.product_id == seed['product']))).price = 99000
        (await db.get(m.ProductOption, addon_id)).price = 9000
        assert (await db.scalar(select(m.Payment))).amount == 77900
    retry = await client.post('/api/v1/orders', json=body, headers={'Idempotency-Key': 'multi-line-fee'})
    assert retry.status_code == 200 and retry.json() == original
    await login(client, 'admin')
    assert (await client.get('/api/v1/orders/'+original['id'])).json() == original
    await login(client, 'barista')
    assert (await client.get('/api/v1/orders/'+original['id'])).json()['order_surcharge'] is None


async def test_admin_outbox_retries_edits_and_rechecks_preferences(client, seed, factory):
    async with factory.begin() as db:
        (await db.get(m.User, seed['admin'])).telegram_id = 12345678
        (await db.get(m.User, seed['customer'])).name = '<b>unsafe & name</b>'
    await login(client, 'customer')
    order = await create_order(client, seed)
    async with factory.begin() as db:
        await db.execute(update(m.Notification).where(m.Notification.user_id != seed['admin']).values(sent_at=m.now()))
    bot = AsyncMock(spec=Bot)
    bot.send_message.side_effect = RuntimeError('Offline simulated failure')
    assert await deliver_one(bot, factory)
    async with factory.begin() as db:
        job = await db.scalar(select(m.Notification).where(m.Notification.user_id == seed['admin']))
        assert job.last_error == 'TRANSIENT_TELEGRAM_ERROR' and job.sent_at is None
        job.next_attempt = m.now()-timedelta(seconds=1)
    bot.send_message.side_effect = None
    bot.send_message.return_value = SimpleNamespace(message_id=100)
    assert await deliver_one(bot, factory)
    text = bot.send_message.call_args.args[1]
    assert '10 000' in text and '35 000' in text and 'BEPUL' in text
    assert '&lt;b&gt;unsafe &amp; name&lt;/b&gt;' in text
    await login(client, 'admin')
    accepted = await client.post('/api/v1/orders/'+order['id']+'/accept', json={'version': 1})
    assert accepted.status_code == 200, accepted.text
    async with factory.begin() as db:
        await db.execute(update(m.Notification).where(m.Notification.user_id != seed['admin']).values(sent_at=m.now()))
    assert await deliver_one(bot, factory)
    assert bot.edit_message_text.call_args.kwargs['message_id'] == 100
    assert bot.send_message.call_count == 2  # Failure and retry; later status edits the message.
    async with factory.begin() as db:
        actor = await db.get(m.User, seed['admin'])
        pref = await telegram_admin.preferences(db, actor)
        pref.support = False
        db.add(m.Notification(user_id=actor.id, required_role='ADMIN', text='Yangi murojaat. /admin orqali oching.'))
    assert await deliver_one(bot, factory)
    assert bot.send_message.call_count == 2
    async with factory.begin() as db:
        actor = await db.get(m.User, seed['admin'])
        actor.active = False
        db.add(m.Notification(user_id=actor.id, order_id=order['id'], text='Buyurtma: NEW'))
    assert await deliver_one(bot, factory)
    assert bot.send_message.call_count == 2


async def test_admin_price_confirmation_and_invalid_callbacks(seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, 'SessionFactory', factory)
    msg, state, bot = message('/admin'), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text = AsyncMock()
    async with factory.begin() as db:
        token = await telegram_admin.issue(db, 'admin')
        await telegram_admin.redeem(db, token, msg.from_user.id)
    async def click(data):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = msg, msg.from_user, 'a:'+data, 'offline-price'
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, state, bot)
        return query
    await click(f"price:{seed['product']}:M:1")
    msg.text = '27000'
    await bot_admin.on_message(msg, state, bot)
    async with factory() as db:
        assert (await db.scalar(select(m.Variant))).price == 25000
    assert not (await click('yes')).answer.call_args.kwargs.get('show_alert')
    async with factory() as db:
        assert (await db.scalar(select(m.Variant))).price == 27000
    assert (await click('yes')).answer.call_args.kwargs['show_alert']
    assert (await click('price')).answer.call_args.kwargs['show_alert']
    msg.chat.type = 'group'
    assert (await click('home')).answer.call_args.kwargs['show_alert']


@pytest.mark.parametrize('receipt_type', ['image', 'pdf'])
async def test_admin_actual_receipt_location_and_payment_confirmation(client, seed, factory, monkeypatch, receipt_type):
    monkeypatch.setattr(bot_admin, 'SessionFactory', factory)
    msg, state, bot = message('/admin'), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text, msg.answer_location = AsyncMock(), AsyncMock()
    async with factory.begin() as db:
        token = await telegram_admin.issue(db, 'admin')
        await telegram_admin.redeem(db, token, msg.from_user.id)
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == 'CARD_TRANSFER'))
        setting.active, setting.recipient, setting.card_number = (
            True,
            "Synthetic payment recipient",
            "8600000000000000",
        )
    await login(client, 'customer')
    order = await create_order(client, seed, method='CARD_TRANSFER', fulfillment='DELIVERY')
    async with factory.begin() as db:
        payment = await db.get(m.Payment, order['payment_id'])
        actor = await db.get(m.User, seed['admin'])
        assert payment is not None and actor is not None
        payment.status = 'PENDING_VERIFICATION'
        _, rows = await bot_admin.payment_card(db, actor, payment.id)
        assert not any(value.startswith(('approve:', 'reject:')) for row in rows for _, value in row)
        payment.status = 'UNPAID'
    buffer = io.BytesIO()
    if receipt_type == 'pdf':
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(buffer)
    else:
        Image.new('RGB', (30, 30), 'white').save(buffer, 'PNG')
    response = await client.post(f"/api/v1/payments/{order['payment_id']}/receipts", files={'file': ('synthetic-receipt', buffer.getvalue(), 'application/octet-stream')})
    assert response.status_code == 200, response.text
    async with factory() as db:
        actor = await db.get(m.User, seed["admin"])
        _, rows = await bot_admin.order_card(db, actor, order["id"], new_order=True)
        markup = bot_admin.keyboard(rows)
        callbacks = {
            button.callback_data: button.style
            for row in markup.inline_keyboard
            for button in row
            if button.callback_data
        }
        assert callbacks[f"a:approve:{order['payment_id']}:2"] == "success"
        assert callbacks[f"a:reject:{order['payment_id']}:2"] == "danger"
    async def click(data):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = msg, msg.from_user, 'a:'+data, 'offline-payment'
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, state, bot)
        assert not query.answer.call_args.kwargs.get('show_alert'), query.answer.call_args
    await click('location:'+order['id'])
    msg.answer_location.assert_awaited_once_with(latitude=41.31, longitude=69.28)
    await click('receipt:'+response.json()['id'])
    send = msg.answer_document if receipt_type == 'pdf' else msg.answer_photo
    assert send.call_args.args[0].path.is_file()
    assert '35 000' in send.call_args.kwargs['caption']
    await click(f"approve:{order['payment_id']}:2")
    async with factory() as db:
        assert (await db.get(m.Payment, order['payment_id'])).status == 'PENDING_VERIFICATION'
    await click('yes')
    async with factory() as db:
        payment = await db.get(m.Payment, order['payment_id'])
        assert payment.status == 'PAID' and payment.amount == 35000 and payment.verifier_id == seed['admin']


async def test_notification_outbox_deduplication_location_and_receipt_delivery(client, seed, factory):
    async with factory.begin() as db:
        (await db.get(m.User, seed['admin'])).telegram_id = 777000111
        setting = await db.scalar(select(m.PaymentSetting).where(m.PaymentSetting.method == 'CARD_TRANSFER'))
        setting.active, setting.recipient, setting.card_number = (
            True,
            "Synthetic payment recipient",
            "8600000000000000",
        )
    await login(client, 'customer')
    order = await create_order(client, seed, method='CARD_TRANSFER', fulfillment='DELIVERY')
    async with factory.begin() as db:
        db_order = await db.get(m.Order, order['id'])
        before_count = await db.scalar(select(func.count()).select_from(m.Notification).where(m.Notification.order_id == order['id'], m.Notification.user_id == seed['admin']))
        await orders.notify(db, db_order, 'NEW')
        after_count = await db.scalar(select(func.count()).select_from(m.Notification).where(m.Notification.order_id == order['id'], m.Notification.user_id == seed['admin']))
        assert before_count == after_count == 1
        await db.execute(update(m.Notification).where(m.Notification.user_id != seed['admin']).values(sent_at=m.now()))

    bot = AsyncMock(spec=Bot)
    bot.send_message.return_value = SimpleNamespace(message_id=501)
    bot.send_location.side_effect = [RuntimeError('Transient location error'), SimpleNamespace(message_id=502)]
    assert await deliver_one(bot, factory)
    async with factory.begin() as db:
        job = await db.scalar(select(m.Notification).where(m.Notification.order_id == order['id'], m.Notification.user_id == seed['admin']))
        assert job.telegram_message_id == 501 and job.telegram_location_message_id is None and job.sent_at is None
        job.next_attempt = m.now() - timedelta(seconds=1)
    assert await deliver_one(bot, factory)
    assert bot.edit_message_text.call_args.kwargs['message_id'] == 501
    bot.send_location.assert_awaited_with(777000111, latitude=41.31, longitude=69.28)
    async with factory() as db:
        job = await db.scalar(select(m.Notification).where(m.Notification.order_id == order['id'], m.Notification.user_id == seed['admin']))
        assert job.telegram_location_message_id == 502 and job.sent_at is not None

    buffer = io.BytesIO()
    Image.new('RGB', (30, 30), 'white').save(buffer, 'PNG')
    upload_res = await client.post(f"/api/v1/payments/{order['payment_id']}/receipts", files={'file': ('receipt.png', buffer.getvalue(), 'image/png')})
    assert upload_res.status_code == 200, upload_res.text
    async with factory.begin() as db:
        await db.execute(update(m.Notification).where(m.Notification.user_id != seed['admin']).values(sent_at=m.now()))
    bot.edit_message_text.return_value = SimpleNamespace(message_id=501)
    bot.send_photo.return_value = SimpleNamespace(message_id=503)
    assert await deliver_one(bot, factory)
    assert bot.send_photo.call_args.args[0] == 777000111
    assert '35 000' in bot.send_photo.call_args.kwargs['caption']
    approval_buttons = {
        button.callback_data
        for row in bot.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
        for button in row
    }
    assert f"a:approve:{order['payment_id']}:2" in approval_buttons
    assert f"a:reject:{order['payment_id']}:2" in approval_buttons
    async with factory() as db:
        receipt_job = await db.scalar(select(m.Notification).where(m.Notification.receipt_id == upload_res.json()['id'], m.Notification.user_id == seed['admin']))
        assert receipt_job.telegram_receipt_message_id == 503


async def test_admin_categories_draft_toggle_guard_search_reset_and_expanded_reports(client, seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, 'SessionFactory', factory)
    await real.run(factory=factory)
    msg, state, bot = message('/admin'), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text = AsyncMock()
    async with factory.begin() as db:
        token = await telegram_admin.issue(db, 'admin')
        await telegram_admin.redeem(db, token, msg.from_user.id)

    async def click(data):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = msg, msg.from_user, 'a:' + data, 'cb-extra'
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, state, bot)
        return query

    for action_data in ('categories:0', f"category:{identity('real:category:hot-coffee')}:0", 'notifications', 'stats:today'):
        res = await click(action_data)
        assert not res.answer.call_args.kwargs.get('show_alert'), action_data

    # Unpriced draft (Bardak choy) cannot be toggled active via callback or button.
    draft_id = identity('real:product:bardak-tea')
    res = await click('product:' + draft_id)
    assert not res.answer.call_args.kwargs.get('show_alert')
    last_markup = msg.edit_text.call_args.kwargs['reply_markup']
    assert not any(b.callback_data and b.callback_data.startswith('a:toggle:') for row in last_markup.inline_keyboard for b in row)
    blocked_toggle = await click(f'toggle:{draft_id}:1')
    assert blocked_toggle.answer.call_args.kwargs['show_alert']

    # Searching a customer resets admin_search FSM state after displaying results.
    await click('search')
    msg.text = 'customer'
    await bot_admin.on_message(msg, state, bot)
    assert await state.get_state() is None

    # Expanded report Summary and Metric (quantity) endpoints work cleanly.
    await login(client, 'customer')
    order = await create_order(client, seed)
    await login(client, 'admin')
    accept_res = await client.post(f"/api/v1/orders/{order['id']}/accept", json={'version': 1})
    assert accept_res.status_code == 200
    cash_res = await client.post(f"/api/v1/payments/{order['payment_id']}/confirm-cash", json={'version': 1, 'amount': 35000}, headers={'Idempotency-Key': 'report-cash-confirm'})
    assert cash_res.status_code == 200
    summary = (await client.get('/api/v1/reports/summary')).json()
    assert summary['paid_orders'] == 1
    assert summary['average_order_value'] == 35000
    assert summary['order_surcharge_total'] == 10000
    assert summary['payment_method_revenue']['CASH'] == 35000
    assert summary['active_customers'] == 1
    assert summary['order_status_counts']['ACCEPTED'] == 1
    products_report = (await client.get('/api/v1/reports/products')).json()
    assert products_report[0]['quantity'] == 1


async def test_branch_api_returns_zero_delivery_fee_consistently(client, seed, factory):
    async with factory.begin() as db:
        legacy_branch = await db.get(m.Branch, seed['branch'])
        legacy_branch.delivery_fee = 10000
        legacy_order = m.Order(
            number='LEGACY-BRANCH-SNAP',
            customer_id=seed['customer'],
            branch_id=seed['branch'],
            fulfillment='DELIVERY',
            subtotal=25000,
            delivery_fee=12000,
            total=37000,
            idempotency_key='legacy-branch-snap',
            request_hash='1' * 64,
        )
        db.add(legacy_order)
        await db.flush()
        legacy_order_id = legacy_order.id

    await login(client, 'admin')
    listed = (await client.get('/api/v1/branches')).json()['items']
    assert listed and all(b['delivery_fee'] == 0 for b in listed)
    single = (await client.get(f"/api/v1/branches/{seed['branch']}")).json()
    assert single['delivery_fee'] == 0
    nearest = (await client.get('/api/v1/geo/nearest', params={'latitude': 41.31, 'longitude': 69.28})).json()
    assert nearest and all(item['branch']['delivery_fee'] == 0 for item in nearest)

    created = (await client.post('/api/v1/branches', json={
        'name': 'Chilonzor', 'address': 'Toshkent', 'latitude': 41.28, 'longitude': 69.21,
        'opens_at': '08:00', 'closes_at': '23:00', 'delivery_fee': 10000,
    })).json()
    assert created['delivery_fee'] == 0
    patched = (await client.patch(f"/api/v1/branches/{created['id']}", json={
        'name': 'Chilonzor', 'address': 'Toshkent', 'latitude': 41.28, 'longitude': 69.21,
        'opens_at': '08:00', 'closes_at': '23:00', 'delivery_fee': 25000, 'version': created['version'],
    })).json()
    assert patched['delivery_fee'] == 0
    async with factory() as db:
        assert (await db.get(m.Branch, created['id'])).delivery_fee == 0
    preserved = (await client.get('/api/v1/orders/' + legacy_order_id)).json()
    assert preserved['delivery_fee'] == 12000 and preserved['total'] == 37000


async def test_auth_profile_exposes_real_telegram_status_without_hardcoding(client, seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, 'SessionFactory', factory)
    login_res = await login(client, 'admin')
    initial_me = (await client.get('/api/v1/auth/me')).json()
    assert login_res.json()['telegram_linked'] is False
    assert initial_me['telegram_linked'] is False
    assert initial_me['telegram_username'] is None
    assert 'telegram_id' not in initial_me and 'token' not in initial_me

    # Username matching an external handle without numeric Telegram link must be denied.
    spoof = message('/admin', telegram_id=999000111)
    spoof.chat.id = spoof.from_user.id
    spoof.from_user.username = 'ibragimov_kh'
    await bot_admin.on_message(spoof, context(), AsyncMock(spec=Bot))
    assert 'ruxsati' in spoof.answer.call_args.args[0]

    async with factory.begin() as db:
        token = await telegram_admin.issue(db, 'admin')
    redeem_msg = message('/start admin_' + token, telegram_id=555444333)
    redeem_msg.chat.id = redeem_msg.from_user.id
    redeem_msg.from_user.username = 'verified_boss'
    await bot_admin.on_message(redeem_msg, context(), AsyncMock(spec=Bot))

    linked_me = (await client.get('/api/v1/auth/me')).json()
    assert linked_me['telegram_linked'] is True
    assert linked_me['telegram_username'] == '@verified_boss'
    assert 'telegram_id' not in linked_me and token not in str(linked_me)

    # Numeric Telegram ID remains the sole authorization key even when username changes.
    follow_up = message('/admin', telegram_id=555444333)
    follow_up.chat.id = follow_up.from_user.id
    follow_up.from_user.username = 'boss_renamed'
    await bot_admin.on_message(follow_up, context(), AsyncMock(spec=Bot))
    assert (await client.get('/api/v1/auth/me')).json()['telegram_username'] == '@boss_renamed'

    async with factory.begin() as db:
        await telegram_admin.unlink(db, 'admin')
    unlinked_me = (await client.get('/api/v1/auth/me')).json()
    assert unlinked_me['telegram_linked'] is False
    assert unlinked_me['telegram_username'] is None


async def test_packaged_product_images_fallback_and_restore_preserve_custom_and_business_data(client, seed, factory, tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage))

    report = await real.run(factory=factory)
    assert report["products_created"] == 16
    assert len(report["images_available"]) == 16 and not report["images_missing"]

    await login(client, "customer")
    order = await create_order(client, seed, key="media-preserve-order")

    async with factory.begin() as db:
        latte_variant = await db.scalar(select(m.Variant).where(m.Variant.product_id == identity("real:product:iced-latte"), m.Variant.size == "S"))
        assert latte_variant is not None
        latte_variant.price = 27000
        packaged_products = list(
            (await db.scalars(select(m.Product).join(m.SeedRecord, m.SeedRecord.resource_id == m.Product.id).where(m.SeedRecord.key.like("real:product:%")))).all()
        )
    assert len(packaged_products) == 16
    draft_id = identity("real:product:bardak-tea")
    assert {p.id for p in packaged_products if p.active} == {p.id for p in packaged_products if p.id != draft_id}
    assert sum(1 for p in packaged_products if not p.active) == 1
    assert all(p.image_path and p.image_path.startswith("catalog-") and p.image_path.endswith(".webp") for p in packaged_products)

    # Simulate missing packaged image files in STORAGE_PATH (e.g. cold Render disk or missing deploy files).
    for path in storage.glob("*.webp"):
        path.unlink()
    assert not list(storage.iterdir())

    await client.post("/api/v1/auth/logout")
    client.headers.pop("X-CSRF-Token", None)
    for p in packaged_products:
        res = await client.get(f"/api/v1/products/{p.id}/image")
        if p.active:
            assert res.status_code == 200
            assert res.headers["content-type"] == "image/webp"
            assert real.catalog_image_name(res.content) == p.image_path
        else:
            assert res.status_code == 404

    await login(client, "admin")
    for p in packaged_products:
        res = await client.get(f"/api/v1/products/{p.id}/image")
        assert res.status_code == 200
        assert res.headers["content-type"] == "image/webp"
        assert real.catalog_image_name(res.content) == p.image_path

    # Administrator custom image upload uses persistent storage and must survive restarts.
    custom_id = identity("real:product:espresso")
    espresso = next(p for p in packaged_products if p.id == custom_id)
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (160, 82, 45)).save(buf, format="PNG")
    upload = await client.post(
        f"/api/v1/products/{custom_id}/image",
        params={"version": espresso.version},
        files={"file": ("custom-espresso.png", buf.getvalue(), "image/png")},
    )
    assert upload.status_code == 200, upload.text
    async with factory() as db:
        updated = await db.get(m.Product, custom_id)
        assert updated is not None and updated.image_path
        custom_name = updated.image_path
        assert custom_name.endswith(".png") and not custom_name.startswith("catalog-")
    assert (storage / custom_name).is_file()
    custom_res = await client.get(f"/api/v1/products/{custom_id}/image")
    assert custom_res.status_code == 200 and custom_res.headers["content-type"] == "image/png"

    # Simulate restart startup seeder when .webp files are absent while custom PNG persists on disk.
    for path in storage.glob("*.webp"):
        path.unlink()
    restarted = await real.run(factory=factory, allow_production=True)
    assert restarted["products_skipped"] == 16
    assert restarted["images_restored"] == 15
    for p in packaged_products:
        if p.id != custom_id:
            assert p.image_path and (storage / p.image_path).is_file()
    assert (storage / custom_name).is_file()
    after_restart = await client.get(f"/api/v1/products/{custom_id}/image")
    assert after_restart.status_code == 200 and after_restart.headers["content-type"] == "image/png"

    # Confirmed price edits, orders, payments, and custom image path must remain intact.
    async with factory() as db:
        preserved_variant = await db.scalar(select(m.Variant).where(m.Variant.product_id == identity("real:product:iced-latte"), m.Variant.size == "S"))
        assert preserved_variant is not None and preserved_variant.price == 27000
        preserved_order = await db.get(m.Order, order["id"])
        preserved_payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order["id"]))
        assert preserved_order is not None and preserved_order.total == order["total"]
        assert preserved_payment is not None and preserved_payment.amount == order["total"]
        assert (await db.get(m.Product, custom_id)).image_path == custom_name

    # Missing custom admin upload must fail closed (404) instead of serving a stale seed image.
    (storage / custom_name).unlink()
    assert (await client.get(f"/api/v1/products/{custom_id}/image")).status_code == 404


async def test_packaged_image_path_security_rejects_traversal_and_invalid_slots(client, seed, factory, tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))

    for bad in (None, "", ".", "..", "../alembic.ini", "sub/catalog-abc.webp", "catalog-../secret.webp", "not-catalog.webp", "catalog-deadbeef.png"):
        assert files.try_resolve(bad) is None
        assert real.resolve_packaged_image(bad, identity("real:product:espresso")) is None

    async with factory.begin() as db:
        product = await db.get(m.Product, seed["product"])
        assert product is not None
        product.image_path = "../../alembic.ini"
    assert (await client.get(f"/api/v1/products/{seed['product']}/image")).status_code == 404


async def test_bot_token_config_and_existing_telegram_id_5098008350_binding(client, seed, factory, monkeypatch):
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)
    synthetic_token = "9088690483:SyntheticTestSecretToken_DoNotUse000"
    cfg = Settings(
        _env_file=None,
        environment="production",
        cookie_secure=True,
        database_url="postgresql+asyncpg://coffeeup@127.0.0.1:5432/coffeeup_test",
        bot_token=synthetic_token,
        seed_real_catalog=True,
    )
    assert cfg.bot_token.split(":", 1)[0] == "9088690483"

    async with factory.begin() as db:
        admin_user = await db.get(m.User, seed["admin"])
        assert admin_user is not None
        admin_user.telegram_id = 5098008350
        admin_user.telegram_username = "@azizov_admin"

    async with factory() as db:
        resolved = await telegram_admin.principal(db, 5098008350)
        assert resolved is not None and resolved.id == seed["admin"] and resolved.role == "ADMIN"

    allowed_msg = message("/admin", telegram_id=5098008350)
    allowed_msg.chat.id = 5098008350
    allowed_msg.from_user.username = "azizov_admin"
    await bot_admin.on_message(allowed_msg, context(), AsyncMock(spec=Bot))
    assert "COFFEEUP | ADMIN" in allowed_msg.answer.call_args.args[0]

    denied_msg = message("/admin", telegram_id=5098008351)
    denied_msg.chat.id = 5098008351
    denied_msg.from_user.username = "stranger"
    await bot_admin.on_message(denied_msg, context(), AsyncMock(spec=Bot))
    assert "ruxsati" in denied_msg.answer.call_args.args[0]

    await login(client, "admin")
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["telegram_linked"] is True
    assert me["telegram_username"] == "@azizov_admin"
    assert "5098008350" not in str(me) and synthetic_token not in str(me)


async def test_admin_price_auto_activates_sale_and_separate_menu_visibility(seed, factory, tmp_path, monkeypatch):
    storage = tmp_path / "admin-vis-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage))
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)
    from app.bot import handlers
    monkeypatch.setattr(handlers, "SessionFactory", factory)

    await real.run(factory=factory)
    bardak_id = identity("real:product:bardak-tea")
    latte_id = identity("real:product:latte")
    async with factory() as db:
        bardak = await db.get(m.Product, bardak_id)
        assert bardak is not None and bardak.menu_visible is True and bardak.active is False
        assert (bardak.price_min, bardak.price_max) == (None, None)

    msg, state, bot = message("/admin"), context(), AsyncMock(spec=Bot)
    msg.chat.id = msg.from_user.id
    msg.edit_text = AsyncMock()
    async with factory.begin() as db:
        token = await telegram_admin.issue(db, "admin")
        await telegram_admin.redeem(db, token, msg.from_user.id)

    async def admin_click(data):
        query = MagicMock(spec=CallbackQuery)
        query.message, query.from_user, query.data, query.id = msg, msg.from_user, "a:" + data, "admin-vis"
        query.answer = AsyncMock()
        await bot_admin.on_callback(query, state, bot)
        return query

    # Setting a confirmed price on unpriced Bardak choy automatically prepares it for sale.
    await admin_click(f"price:{bardak_id}:M:1")
    msg.text = "14000"
    await bot_admin.on_message(msg, state, bot)
    assert not (await admin_click("yes")).answer.call_args.kwargs.get("show_alert")

    async with factory() as db:
        bardak_after = await db.get(m.Product, bardak_id)
        variant = await db.scalar(select(m.Variant).where(m.Variant.product_id == bardak_id))
        assert bardak_after is not None and bardak_after.active is True and bardak_after.menu_visible is True
        assert (bardak_after.price_min, bardak_after.price_max) == (None, None)
        assert variant is not None and variant.price == 14000

    # Customer bot now lets user order Bardak choy and also pick Latte S/L + HOT/COLD.
    cust_msg, cust_state = message(telegram_id=987654), context()
    cust_msg.answer_photo = AsyncMock()
    cust_query = MagicMock(spec=CallbackQuery)
    cust_query.message, cust_query.from_user, cust_query.answer = cust_msg, cust_msg.from_user, AsyncMock()
    cust_query.data = "branch:" + seed["branch"]
    await handlers.on_callback(cust_query, cust_state, bot)
    cust_query.data = "product:" + bardak_id
    await handlers.on_callback(cust_query, cust_state, bot)
    assert "14 000 so‘m" in cust_msg.answer_photo.call_args.kwargs["caption"]
    cust_query.data = "product:" + latte_id
    await handlers.on_callback(cust_query, cust_state, bot)
    assert "20 000 – 25 000 so‘m" in cust_msg.answer_photo.call_args.kwargs["caption"]
    latte_markup = cust_msg.answer_photo.call_args.kwargs["reply_markup"]
    assert any(b.callback_data == "temp:HOT" for r in latte_markup.inline_keyboard for b in r)
    cust_msg.edit_text = AsyncMock()
    cust_query.data = "temp:HOT"
    await handlers.on_callback(cust_query, cust_state, bot)
    flavor_markup = cust_msg.answer.call_args.kwargs["reply_markup"]
    assert any(b.callback_data == "flavor:0" for r in flavor_markup.inline_keyboard for b in r)

    # Admin can toggle menu_visible independently of active saleability.
    async with factory() as db:
        latte_v = (await db.get(m.Product, latte_id)).version
    assert not (await admin_click(f"menuvis:{latte_id}:{latte_v}")).answer.call_args.kwargs.get("show_alert")
    async with factory() as db:
        hidden_latte = await db.get(m.Product, latte_id)
        assert hidden_latte is not None and hidden_latte.menu_visible is False and hidden_latte.active is True

    cust_msg.answer.reset_mock()
    cust_query.data = "menu"
    await handlers.on_callback(cust_query, cust_state, bot)
    menu_cbs = [b.callback_data for r in cust_msg.answer.call_args.kwargs["reply_markup"].inline_keyboard for b in r]
    assert "product:" + latte_id not in menu_cbs

    # Repeat seeder run is idempotent: no duplicates, custom visibility and confirmed price preserved.
    repeat = await real.run(factory=factory)
    assert repeat["products_created"] == 0 and repeat["products_skipped"] == 16
    async with factory() as db:
        same_bardak = await db.get(m.Product, bardak_id)
        same_latte = await db.get(m.Product, latte_id)
        assert same_bardak is not None and same_bardak.active is True
        assert same_latte is not None and same_latte.menu_visible is False and same_latte.active is True
        assert (await db.scalar(select(func.count()).select_from(m.SeedRecord).where(m.SeedRecord.key.like("real:product:%")))) == 16




