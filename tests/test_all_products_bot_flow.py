import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy import func, select

from app.bot import admin as bot_admin
from app.bot import handlers
from app.core.business import is_coffee_product, ordered_temperatures, supports_sugar
from app.core.errors import DomainError
from app.db import models as m
from app.modules import catalog, customers, files, orders, telegram_admin
from app.modules import schemas as s
from app.seeders import real
from app.seeders.base import identity
from tests.conftest import login

REAL_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app/seeders/real_catalog.json"
REAL_ENTRIES = json.loads(REAL_CATALOG_PATH.read_text("utf-8"))["products"]
ALL_REAL_SLUGS = [entry["slug"] for entry in REAL_ENTRIES]


def _message(text: str = "", telegram_id: int = 789456) -> MagicMock:
    event = MagicMock(spec=Message)
    event.from_user = SimpleNamespace(id=telegram_id, full_name="All Catalog Tester")
    event.chat = SimpleNamespace(type="private", id=telegram_id)
    event.text = text
    event.photo = event.document = event.contact = event.location = None
    event.answer = AsyncMock()
    event.answer_document = AsyncMock()
    event.answer_photo = AsyncMock()
    event.edit_text = AsyncMock()
    return event


def _context(telegram_id: int = 789456) -> FSMContext:
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=telegram_id, user_id=telegram_id),
    )


async def _callback(msg: MagicMock, state: FSMContext, bot: Bot, data: str) -> MagicMock:
    event = MagicMock(spec=CallbackQuery)
    event.id = f"cb-{data[:20]}"
    event.message = msg
    event.from_user = msg.from_user
    event.answer = AsyncMock()
    event.data = data
    await handlers.on_callback(event, state, bot)
    return event


def _last_card(msg: MagicMock) -> tuple[list[str], str]:
    if msg.answer_photo.called:
        kwargs = msg.answer_photo.call_args.kwargs
        markup = kwargs["reply_markup"]
        text = kwargs["caption"]
    elif msg.edit_text.called:
        kwargs = msg.edit_text.call_args.kwargs
        markup = kwargs["reply_markup"]
        text = msg.edit_text.call_args.args[0]
    else:
        kwargs = msg.answer.call_args.kwargs
        markup = kwargs["reply_markup"]
        text = msg.answer.call_args.args[0]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
    return callbacks, text


def _reset_mocks(msg: MagicMock) -> None:
    msg.answer.reset_mock()
    msg.answer_photo.reset_mock()
    msg.edit_text.reset_mock()


async def test_all_16_real_products_baseline_draft_and_confirmed_guards(
    seed, factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    storage = tmp_path / "baseline-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(
        real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage)
    )
    monkeypatch.setattr(handlers, "SessionFactory", factory)

    await real.run(factory=factory)
    assert len(REAL_ENTRIES) == 16

    state, bot, msg = _context(), AsyncMock(spec=Bot), _message()
    await _callback(msg, state, bot, "branch:" + seed["branch"])

    confirmed_slugs = {entry["slug"] for entry in REAL_ENTRIES if entry["slug"] != "bardak-tea"}
    assert len(confirmed_slugs) == 15
    for entry in REAL_ENTRIES:
        slug = entry["slug"]
        product_id = identity("real:product:" + slug)
        _reset_mocks(msg)
        await _callback(msg, state, bot, "product:" + product_id)
        cbs, text = _last_card(msg)
        assert msg.answer_photo.called, f"Missing Telegram image for {slug}"
        assert isinstance(msg.answer_photo.call_args.args[0], BufferedInputFile)
        assert "Fayl topilmadi" not in text

        if slug in confirmed_slugs:
            assert "so‘m" in text
            assert not any(c.startswith("menu") for c in cbs)
            assert "stepback" in cbs
        else:
            assert "Narxi tez orada belgilanadi" in text
            assert not any(
                c.startswith(("temp:", "flavor:", "size:", "sugar:", "option:", "pickqty:", "add"))
                for c in cbs
            ), f"Unpriced product {slug} exposed ordering buttons: {cbs}"
            await state.update_data(product_id=product_id)
            _reset_mocks(msg)
            await _callback(msg, state, bot, "add")
            assert any(w in msg.answer.call_args.args[0] for w in ("Narx", "faol emas"))

    # Service layer also rejects unpriced Bardak choy cleanly.
    async with factory.begin() as db:
        cust = await handlers.customer(db, 789456, "Draft Guard")
        bardak = await db.get(m.Product, identity("real:product:bardak-tea"))
        assert bardak is not None
        bardak.active = True
        with pytest.raises(DomainError, match="Narx hali tasdiqlanmagan"):
            await customers.validate_item(
                db, s.CartItemIn(product_id=bardak.id, size="M")
            )
        cart = await customers.cart_out(db, cust)
        assert cart["items"] == []
        stale_unpriced_item = m.CartItem(
            cart_id=cart["id"],
            product_id=bardak.id,
            size="M",
            temperature="COLD",
            flavor="Klassik",
            sugar=0,
            option_ids=[],
            quantity=1,
            version=1,
        )
        await customers.reconcile_cart_item(db, stale_unpriced_item)
        with pytest.raises(DomainError, match="Narx hali tasdiqlanmagan"):
            await customers.validate_item(
                db, s.CartItemIn.model_validate(stale_unpriced_item)
            )
        bardak.active = False


async def test_mandatory_business_catalog_pricing_and_hot_cold_equality(
    seed, factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from app.modules import orders

    storage = tmp_path / "pricing-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(
        real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage)
    )

    report = await real.run(factory=factory)
    assert (report["active_products"], report["draft_products"]) == (15, 1)
    assert report["price_confirmation_required"] == ["bardak-tea"]

    expected_sizes: dict[str, dict[str, int]] = {
        "milkshake": {"S": 20000, "L": 25000},
        "chocolate-milkshake": {"S": 20000, "L": 25000},
        "mojito": {"M": 25000},
        "americano": {"S": 20000, "L": 25000},
        "latte": {"S": 20000, "L": 25000},
        "cappuccino": {"S": 20000, "L": 25000},
        "iced-latte": {"S": 25000, "L": 25000},
        "espresso": {"S": 20000, "L": 20000},
        "medovik": {"M": 10000},
        "brownie": {"M": 10000},
        "croissant": {"M": 10000},
        "pie": {"M": 10000},
        "baklava": {"M": 10000},
        "choco-fruit": {"M": 30000},
        "lemon-tea": {"M": 15000},
    }

    async with factory.begin() as db:
        user = await handlers.customer(db, 789456, "Pricing Audit")
        for slug, size_map in expected_sizes.items():
            pid = identity("real:product:" + slug)
            prod = await db.get(m.Product, pid)
            assert prod is not None and prod.active is True
            rows = (await db.scalars(select(m.Variant).where(m.Variant.product_id == pid))).all()
            assert {v.size: v.price for v in rows} == size_map, slug

        dessert_prices = {
            entry["slug"]: entry["price"]
            for entry in REAL_ENTRIES
            if entry["category"] == "desserts"
        }
        assert dessert_prices
        for slug, expected_price in dessert_prices.items():
            pid = identity("real:product:" + slug)
            product = await db.get(m.Product, pid)
            assert product is not None
            quote = await orders.price(
                db,
                user,
                s.Checkout(
                    branch_id=seed["branch"],
                    fulfillment="PICKUP",
                    payment_method="CASH",
                    items=[
                        s.CartItemIn(
                            product_id=pid,
                            size="M",
                            temperature=product.temperatures[0],
                            flavor=product.flavors[0],
                            sugar=product.sugar_levels[0],
                        )
                    ],
                ),
            )
            assert quote.subtotal == expected_price, slug

        # HOT and COLD prices are strictly identical across all 5 coffee products.
        for coffee_slug in ("americano", "latte", "cappuccino", "iced-latte", "espresso"):
            pid = identity("real:product:" + coffee_slug)
            prod = await db.get(m.Product, pid)
            assert prod is not None and set(prod.temperatures) == {"HOT", "COLD"}
            for size, expected_price in expected_sizes[coffee_slug].items():
                hot_quote = await orders.price(
                    db,
                    user,
                    s.Checkout(
                        branch_id=seed["branch"],
                        fulfillment="PICKUP",
                        payment_method="CASH",
                        items=[s.CartItemIn(product_id=pid, size=size, temperature="HOT", flavor=prod.flavors[0])],
                    ),
                )
                cold_quote = await orders.price(
                    db,
                    user,
                    s.Checkout(
                        branch_id=seed["branch"],
                        fulfillment="PICKUP",
                        payment_method="CASH",
                        items=[s.CartItemIn(product_id=pid, size=size, temperature="COLD", flavor=prod.flavors[0])],
                    ),
                )
                assert hot_quote.subtotal == expected_price
                assert cold_quote.subtotal == expected_price
                assert hot_quote.total == cold_quote.total == expected_price + 10000

        # Section 09 canonical multi-item order example: Small HOT Americano (20k) + Large COLD Cappuccino (25k) + Medovik (10k) = 55k + 10k = 65k.
        example_quote = await orders.price(
            db,
            user,
            s.Checkout(
                branch_id=seed["branch"],
                fulfillment="DELIVERY",
                payment_method="CASH",
                address=s.AddressIn(address="Toshkent, Amir Temur 10"),
                items=[
                    s.CartItemIn(product_id=identity("real:product:americano"), size="S", temperature="HOT"),
                    s.CartItemIn(product_id=identity("real:product:cappuccino"), size="L", temperature="COLD"),
                    s.CartItemIn(product_id=identity("real:product:medovik"), size="M", temperature="COLD"),
                ],
            ),
        )
        assert (
            example_quote.subtotal,
            example_quote.order_surcharge,
            example_quote.delivery_fee,
            example_quote.total,
        ) == (55000, 10000, 0, 65000)

        # Unpriced Bardak choy stays inactive and rejected cleanly.
        bardak_id = identity("real:product:bardak-tea")
        bardak = await db.get(m.Product, bardak_id)
        assert bardak is not None and bardak.active is False
        assert (await db.scalars(select(m.Variant).where(m.Variant.product_id == bardak_id))).all() == []
        with pytest.raises(DomainError):
            await customers.validate_item(db, s.CartItemIn(product_id=bardak_id, size="M"))


async def test_lower_priced_products_checkout_through_http_without_branch_minimum(
    client, seed, factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    storage = tmp_path / "low-priced-checkout-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(
        real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage)
    )
    await real.run(factory=factory)

    products = (
        ("medovik", "M", 10000),
        ("lemon-tea", "M", 15000),
        ("americano", "S", 20000),
        ("latte", "L", 25000),
    )
    methods = ("CASH", "CARD_TRANSFER", "QR_TRANSFER")
    async with factory.begin() as db:
        branch = await db.get(m.Branch, seed["branch"])
        assert branch is not None
        branch.minimum_order = 100000
        card = await db.scalar(
            select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER")
        )
        qr = await db.scalar(
            select(m.PaymentSetting).where(m.PaymentSetting.method == "QR_TRANSFER")
        )
        assert card is not None and qr is not None
        card.active, card.recipient, card.card_number = True, "Test recipient", "8600000000000000"
        qr.active, qr.qr_path = True, "qr-test.png"

    await login(client, "customer")
    for slug, size, expected_price in products:
        product_id = identity("real:product:" + slug)
        async with factory() as db:
            product = await db.get(m.Product, product_id)
            assert product is not None and product.active
            item = s.CartItemIn(
                product_id=product_id,
                size=size,
                temperature=product.temperatures[0],
                flavor=product.flavors[0],
                sugar=product.sugar_levels[0],
            ).model_dump(mode="json")

        for fulfillment in ("PICKUP", "DELIVERY"):
            for method in methods:
                body = {
                    "branch_id": seed["branch"],
                    "fulfillment": fulfillment,
                    "payment_method": method,
                    "items": [item],
                }
                if fulfillment == "DELIVERY":
                    body["address"] = {"address": "Test address"}
                quote_response = await client.post("/api/v1/orders/quote", json=body)
                assert quote_response.status_code == 200, quote_response.text
                quote = quote_response.json()
                assert (
                    quote["subtotal"],
                    quote["order_surcharge"],
                    quote["delivery_fee"],
                    quote["total"],
                ) == (expected_price, 10000, 0, expected_price + 10000)

                body["expected_total"] = quote["total"]
                order_response = await client.post(
                    "/api/v1/orders",
                    json=body,
                    headers={"Idempotency-Key": f"low-{slug}-{fulfillment}-{method}"},
                )
                assert order_response.status_code == 200, order_response.text
                order = order_response.json()
                assert (order["subtotal"], order["order_surcharge"], order["delivery_fee"], order["total"]) == (
                    expected_price,
                    10000,
                    0,
                    expected_price + 10000,
                )

    empty_cart = {
        "branch_id": seed["branch"],
        "fulfillment": "PICKUP",
        "payment_method": "CASH",
        "items": [],
    }
    assert (await client.post("/api/v1/orders/quote", json=empty_cart)).status_code == 422
    empty_cart["expected_total"] = 10000
    assert (
        await client.post(
            "/api/v1/orders",
            json=empty_cart,
            headers={"Idempotency-Key": "low-empty-cart"},
        )
    ).status_code == 422

    async with factory() as db:
        admin_id = await db.scalar(select(m.User.id).where(m.User.role == "ADMIN"))
        notices = await db.scalar(
            select(func.count())
            .select_from(m.Notification)
            .where(
                m.Notification.user_id == admin_id,
                m.Notification.event == "NEW",
            )
        )
        assert notices == len(products) * 2 * len(methods)


async def test_brownie_checkout_repairs_stale_single_variant_cart(seed, factory, tmp_path, monkeypatch):
    storage = tmp_path / "brownie-checkout-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(
        real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage)
    )
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    await real.run(factory=factory)

    brownie_id = identity("real:product:brownie")
    async with factory.begin() as db:
        user = await handlers.customer(db, 789456, "Brownie Checkout")
        user.phone = "+998901112233"
        branch = await db.get(m.Branch, seed["branch"])
        assert branch is not None
        branch.minimum_order = 100000
        await customers.execute(
            "cart",
            "add",
            db,
            user,
            body=s.CartItemIn(
                product_id=brownie_id,
                size="M",
                temperature="COLD",
                flavor="Klassik",
                sugar=0,
            ),
        )
        item = await db.scalar(select(m.CartItem))
        assert item is not None
        # This is a cart entry added against the old size/temperature configuration.
        item.size = "S"
        item.temperature = "HOT"
        direct_quote = await orders.price(
            db,
            user,
            s.Checkout(
                branch_id=seed["branch"],
                fulfillment="PICKUP",
                payment_method="CASH",
                items=[
                    s.CartItemIn(
                        product_id=brownie_id,
                        size="S",
                        temperature="HOT",
                        flavor="Klassik",
                        sugar=0,
                    )
                ],
            ),
        )
        assert direct_quote.subtotal == 10000
        assert (direct_quote.items[0].size, direct_quote.items[0].temperature) == (
            "M",
            "COLD",
        )

    state, bot, msg = _context(), AsyncMock(spec=Bot), _message()
    await handlers.show_cart(msg, 789456, "Brownie Checkout")
    assert "10 000 so‘m" in msg.answer.call_args.args[0]
    assert "Davom etishdan oldin" not in msg.answer.call_args.args[0]
    async with factory.begin() as db:
        item = await db.scalar(select(m.CartItem))
        assert item is not None
        item.size = "S"
        item.temperature = "HOT"
    await _callback(msg, state, bot, "checkout")
    assert any("Buyurtma qaysi filialga yuborilsin?" in call.args[0] for call in msg.answer.call_args_list)

    async with factory() as db:
        item = await db.scalar(select(m.CartItem))
        assert item is not None and (item.size, item.temperature) == ("M", "COLD")

    _reset_mocks(msg)
    await _callback(msg, state, bot, "cbranch:" + seed["branch"])
    await _callback(msg, state, bot, "fulfill:PICKUP")
    _reset_mocks(msg)
    await _callback(msg, state, bot, "pay:CASH")
    assert "20 000 so‘m" in msg.answer.call_args.args[0]
    _reset_mocks(msg)
    await _callback(msg, state, bot, "confirm")

    async with factory() as db:
        order = await db.scalar(select(m.Order))
        assert order is not None
        assert (order.subtotal, order.order_surcharge, order.delivery_fee, order.total) == (
            10000,
            10000,
            0,
            20000,
        )
        order_item = await db.scalar(select(m.OrderItem).where(m.OrderItem.order_id == order.id))
        assert order_item is not None
        assert order_item.snapshot["size"] == "M"
        assert order_item.snapshot["temperature"] == "COLD"
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 0


@pytest.mark.parametrize("slug", [*ALL_REAL_SLUGS, "custom-raff"])
async def test_every_product_full_dynamic_order_flow_and_persistence(
    slug: str, seed, factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    storage = tmp_path / f"product-{slug}"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(
        real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage)
    )
    monkeypatch.setattr(handlers, "SessionFactory", factory)

    await real.run(factory=factory)

    async with factory.begin() as db:
        if slug == "custom-raff":
            coffee_cat = await db.get(m.Category, identity("real:category:hot-coffee"))
            assert coffee_cat is not None
            custom_prod = m.Product(
                id=identity("test:custom-raff"),
                category_id=coffee_cat.id,
                name="Raff Kofe",
                description="Admin qo‘shgan maxsus kofe",
                active=True,
                menu_visible=True,
                flavors=["Klassik", "Vanil"],
                temperatures=["HOT", "COLD"],
                sugar_levels=[0, 1, 2, 3],
                sort_order=200,
            )
            db.add(custom_prod)
            await db.flush()
            db.add_all(
                [
                    m.Variant(product_id=custom_prod.id, size="S", price=22000),
                    m.Variant(product_id=custom_prod.id, size="M", price=27000),
                ]
            )
            target_id = custom_prod.id
        else:
            target_id = identity("real:product:" + slug)
            prod = await db.get(m.Product, target_id)
            assert prod is not None
            existing_vars = (
                await db.scalars(select(m.Variant).where(m.Variant.product_id == target_id))
            ).all()
            if not existing_vars:
                prod.active = True
                prod.price_min = None
                prod.price_max = None
                db.add_all(
                    [
                        m.Variant(product_id=target_id, size="S", price=18000),
                        m.Variant(product_id=target_id, size="M", price=23000),
                    ]
                )

        # Configure one global coffee syrup addon to exercise addon toggles & line price math.
        syrup = m.ProductOption(
            id=identity("test:option:choco-syrup"),
            name="Shokolad siropi",
            kind="TOPPING",
            price=4000,
            active=True,
            product_ids=[],
        )
        db.add(syrup)
        await db.flush()

        prod_obj = await db.get(m.Product, target_id)
        assert prod_obj is not None
        cat_obj = await db.get(m.Category, prod_obj.category_id)
        assert cat_obj is not None
        variants = list(
            (await db.scalars(select(m.Variant).where(m.Variant.product_id == target_id))).all()
        )
        is_coffee = is_coffee_product(prod_obj, cat_obj)
        temps = ordered_temperatures(prod_obj.temperatures)
        has_sugar = supports_sugar(prod_obj, cat_obj)
        flavors = list(prod_obj.flavors)
        expect_temp = is_coffee or len(temps) > 1
        expect_flavor = len(flavors) > 1
        expect_size = len(variants) > 1
        expect_options = is_coffee

    state, bot, msg = _context(), AsyncMock(spec=Bot), _message()
    await _callback(msg, state, bot, "branch:" + seed["branch"])

    _reset_mocks(msg)
    await _callback(msg, state, bot, "product:" + target_id)

    expected_temp = temps[0]
    expected_flavor = flavors[-1] if expect_flavor else flavors[0]
    expected_size = sorted(variants, key=lambda v: v.price)[-1].size
    expected_sugar = 2 if has_sugar else 0
    expected_addons = 4000 if expect_options else 0
    expected_base = next(v.price for v in variants if v.size == expected_size)

    if expect_temp:
        cbs, txt = _last_card(msg)
        if is_coffee:
            assert "Kofeni qanday haroratda xohlaysiz" in txt
            if len(temps) == 1:
                assert "Retsept bo‘yicha" in txt
        expected_temp = temps[-1]
        assert f"temp:{expected_temp}" in cbs
        _reset_mocks(msg)
        await _callback(msg, state, bot, f"temp:{expected_temp}")

    if expect_flavor:
        cbs, txt = _last_card(msg)
        assert "Ta’mini tanlang" in txt
        idx = len(flavors) - 1
        assert f"flavor:{idx}" in cbs
        _reset_mocks(msg)
        await _callback(msg, state, bot, f"flavor:{idx}")

    if expect_size:
        cbs, txt = _last_card(msg)
        assert "Hajmini tanlang" in txt
        assert f"size:{expected_size}" in cbs
        _reset_mocks(msg)
        await _callback(msg, state, bot, f"size:{expected_size}")

    if has_sugar:
        cbs, txt = _last_card(msg)
        assert "Shakar miqdorini tanlang" in txt
        assert "sugar:2" in cbs
        _reset_mocks(msg)
        await _callback(msg, state, bot, "sugar:2")

    if expect_options:
        cbs, txt = _last_card(msg)
        assert "Qo‘shimchalarni tanlang" in txt
        option_cb = next(c for c in cbs if c.startswith("option:"))
        _reset_mocks(msg)
        await _callback(msg, state, bot, option_cb)
        cbs, _ = _last_card(msg)
        assert "optdone" in cbs
        _reset_mocks(msg)
        await _callback(msg, state, bot, "optdone")

    # Summary step: increment quantity, verify back navigation works, return forward, then add.
    cbs, txt = _last_card(msg)
    assert "Mahsulot:" in txt and "Miqdor: 1 dona" in txt and "Narxi:" in txt
    assert "add" in cbs and "stepback" in cbs
    if expect_options or expect_size or expect_flavor or expect_temp or has_sugar:
        _reset_mocks(msg)
        await _callback(msg, state, bot, "stepback")
        back_cbs, _ = _last_card(msg)
        assert not any(c == "add" for c in back_cbs), "stepback must return to previous step"
        if expect_options:
            await _callback(msg, state, bot, "optdone")
        elif has_sugar:
            await _callback(msg, state, bot, "sugar:2")
        elif expect_size:
            await _callback(msg, state, bot, f"size:{expected_size}")
        elif expect_flavor:
            await _callback(msg, state, bot, f"flavor:{len(flavors) - 1}")
        elif expect_temp:
            await _callback(msg, state, bot, f"temp:{expected_temp}")

    _reset_mocks(msg)
    await _callback(msg, state, bot, "pickqty:1")
    _, qty_txt = _last_card(msg)
    expected_unit = expected_base + expected_addons
    expected_line = expected_unit * 2
    assert "2 dona" in qty_txt
    assert f"{expected_line:,}".replace(",", " ") in qty_txt

    _reset_mocks(msg)
    await _callback(msg, state, bot, "add")
    add_text = msg.answer.call_args.args[0]
    add_cbs = [
        b.callback_data
        for r in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
        for b in r
    ]
    assert "Mahsulot savatga qo'shildi" in add_text
    assert add_cbs == ["menu", "cart", "checkout"]

    # Double-tap / stale add button after insertion must NOT add duplicate line.
    _reset_mocks(msg)
    await _callback(msg, state, bot, "add")
    assert "Tanlov eskirgan" in msg.answer.call_args.args[0]

    async with factory() as db:
        rows = (await db.scalars(select(m.CartItem))).all()
        assert len(rows) == 1
        saved = rows[0]
        saved_id = saved.id
        assert saved.product_id == target_id
        assert saved.quantity == 2
        assert saved.size == expected_size
        assert saved.temperature == expected_temp
        assert saved.flavor == expected_flavor
        assert saved.sugar == expected_sugar

    # Remove product from cart and verify PostgreSQL cart returns to empty cleanly.
    _reset_mocks(msg)
    await _callback(msg, state, bot, "remove:" + saved_id)
    assert "Hali ichimlik tanlamadingiz" in msg.answer.call_args.args[0]
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 0


async def test_cart_persistence_distinct_configs_restart_checkout_and_admin_notification(
    seed, factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    storage = tmp_path / "cart-checkout-storage"
    storage.mkdir()
    monkeypatch.setattr(files, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(catalog, "settings", lambda: SimpleNamespace(storage_path=storage))
    monkeypatch.setattr(
        real, "settings", lambda: SimpleNamespace(environment="test", storage_path=storage)
    )
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    monkeypatch.setattr(bot_admin, "SessionFactory", factory)

    await real.run(factory=factory)
    americano_id = identity("real:product:americano")
    lemon_tea_id = identity("real:product:lemon-tea")
    bardak_tea_id = identity("real:product:bardak-tea")

    async with factory.begin() as db:
        cust = await handlers.customer(db, 789456, "Persistent Shopper")
        cust.phone = "+998901112233"
        admin_token = await telegram_admin.issue(db, "admin")
        admin_user = await telegram_admin.redeem(db, admin_token, 5098008350, "ibragimov_kh")
        card_setting = await db.scalar(
            select(m.PaymentSetting).where(m.PaymentSetting.method == "CARD_TRANSFER")
        )
        if card_setting is None:
            db.add(
                m.PaymentSetting(
                    method="CARD_TRANSFER",
                    active=True,
                    recipient="COFFEEUP MCHJ",
                    card_number="8600123456789012",
                )
            )
        else:
            card_setting.active = True
            card_setting.recipient = "COFFEEUP MCHJ"
            card_setting.card_number = "8600123456789012"

    # Admin updates S, L, fixed price, Bardak choy missing price/toggle, flavors, and temperatures via Admin Bot.
    a_state, a_bot, a_msg = _context(5098008350), AsyncMock(spec=Bot), _message("/admin", 5098008350)

    async def admin_cb(data: str):
        q = MagicMock(spec=CallbackQuery)
        q.message, q.from_user, q.data, q.id = a_msg, a_msg.from_user, "a:" + data, "adm-1"
        q.answer = AsyncMock()
        await bot_admin.on_callback(q, a_state, a_bot)
        return q

    for pid, size, price, ver in (
        (americano_id, "S", 18000, 1),
        (americano_id, "L", 24000, 2),
        (lemon_tea_id, "M", 12000, 1),
        (bardak_tea_id, "M", 14000, 1),
    ):
        await admin_cb(f"price:{pid}:{size}:{ver}")
        a_msg.text = str(price)
        await bot_admin.on_message(a_msg, a_state, a_bot)
        await admin_cb("yes")

    # Admin toggles Bardak choy off and back on, and adds Karamel flavor to Amerikano.
    await admin_cb(f"toggle:{bardak_tea_id}:2")
    async with factory() as db:
        assert (await db.get(m.Product, bardak_tea_id)).active is False
    await admin_cb(f"toggle:{bardak_tea_id}:3")
    await admin_cb(f"flavors:{americano_id}")
    await admin_cb(f"tf:{americano_id}:1:3")

    # Routine seeder re-run must preserve admin edits and updated prices.
    await real.run(factory=factory)
    async with factory() as db:
        amer_vars = (
            await db.scalars(select(m.Variant).where(m.Variant.product_id == americano_id))
        ).all()
        assert {v.size: v.price for v in amer_vars} == {"S": 18000, "L": 24000}
        amer_prod = await db.get(m.Product, americano_id)
        assert amer_prod is not None and amer_prod.flavors == ["Klassik", "Karamel"]

    state, bot, msg = _context(), AsyncMock(spec=Bot), _message()
    await _callback(msg, state, bot, "branch:" + seed["branch"])

    # Add Amerikano (HOT, Klassik, S, Shakarsiz) AND Amerikano (COLD, Karamel, L, Ko'p) AND Limon choy -> 3 distinct cart lines.
    for step_seq in (
        ("product:" + americano_id, "temp:HOT", "flavor:0", "size:S", "sugar:0", "add"),
        ("product:" + americano_id, "temp:COLD", "flavor:1", "size:L", "sugar:3", "add"),
        ("product:" + lemon_tea_id, "add"),
    ):
        for step in step_seq:
            await _callback(msg, state, bot, step)

    async with factory() as db:
        items = (await db.scalars(select(m.CartItem).order_by(m.CartItem.created_at))).all()
        assert len(items) == 3
        lemon_item_id = next(it.id for it in items if it.product_id == lemon_tea_id)

    # Simulate bot restart (brand-new FSMContext with empty MemoryStorage).
    restarted_state = _context()
    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, "cart")
    cart_text = msg.answer.call_args.args[0]
    assert "Amerikano" in cart_text and "Limon choy" in cart_text
    assert "54 000 so‘m" in cart_text  # 18 000 + 24 000 + 12 000
    assert "10 000 so‘m" in cart_text
    assert "BEPUL" in cart_text
    assert "64 000 so‘m" in cart_text

    # Decrement Limon choy qty 1 -> 0 removes it cleanly; clearing requires confirmation.
    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, f"qty:{lemon_item_id}:-1")
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 2

    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, "clearcart")
    assert "tasdiqlaysizmi" in msg.answer.call_args.args[0]
    await _callback(msg, restarted_state, bot, "cart")  # Cancel clear keeps items!
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.CartItem)) == 2

    # Checkout after bot restart recovers missing branch_id via cbranch:, collects GPS delivery & payment.
    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, "checkout")
    checkout_cbs = [
        b.callback_data
        for r in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard
        for b in r
    ]
    assert "cbranch:" + seed["branch"] in checkout_cbs
    await _callback(msg, restarted_state, bot, "cbranch:" + seed["branch"])
    await _callback(msg, restarted_state, bot, "fulfill:DELIVERY")
    msg.location = SimpleNamespace(latitude=41.3111, longitude=69.2797)
    await handlers.on_message(msg, restarted_state, bot)
    msg.location = None
    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, "pay:CARD_TRANSFER")
    quote_txt = msg.answer.call_args.args[0]
    assert "42 000 so‘m" in quote_txt and "10 000 so‘m" in quote_txt and "52 000 so‘m" in quote_txt

    # Mid-checkout price change requires customer re-confirmation instead of using stale quote.
    await admin_cb(f"price:{americano_id}:L:4")
    a_msg.text = "26000"
    await bot_admin.on_message(a_msg, a_state, a_bot)
    await admin_cb("yes")

    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, "confirm")
    assert "Mahsulot narxi yangilandi" in msg.answer.call_args.args[0]
    assert "44 000 so‘m" in msg.answer.call_args.args[0] and "54 000 so‘m" in msg.answer.call_args.args[0]

    _reset_mocks(msg)
    await _callback(msg, restarted_state, bot, "confirm")
    assert any(
        "BUYURTMANGIZ QABUL QILINDI!" in call.args[0]
        for call in msg.answer.call_args_list
    )

    # Admin notification card renders every line item config, unit price, and GPS coordinates;
    # later price edit never mutates historical order snapshot.
    await admin_cb(f"price:{americano_id}:S:5")
    a_msg.text = "99000"
    await bot_admin.on_message(a_msg, a_state, a_bot)
    await admin_cb("yes")

    async with factory() as db:
        order = await db.scalar(select(m.Order))
        assert order is not None
        payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
        assert payment is not None and payment.status == "UNPAID"
        assert (order.subtotal, order.order_surcharge, order.delivery_fee, order.total) == (
            44000,
            10000,
            0,
            54000,
        )
        card_text, _ = await bot_admin.order_card(db, admin_user, order.id, new_order=True)
        assert "Amerikano" in card_text
        assert "Issiq" in card_text and "Sovuq" in card_text
        assert "Kichik" in card_text and "Katta" in card_text
        assert "Karamel" in card_text
        assert "Shakarsiz" in card_text and "Ko‘p" in card_text
        assert "41.31110, 69.27970" in card_text
        assert "10 000 so‘m" in card_text and "BEPUL" in card_text
