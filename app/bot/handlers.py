"""Telegram transport: collect choices, call the same application services as HTTP."""
import asyncio
import io
import logging
import secrets
import weakref
from collections.abc import Sequence
from html import escape
from typing import Any

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    CopyTextButton,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import customer
from app.bot.ui import (
    CONTACT,
    LOCATION,
    MENU,
    answer_with_contact,
    edit_or_answer_card,
    inline,
    money,
    normalize_menu_text,
    product_button_label,
    product_emoji,
    safe_clear_markup,
    send_product_card,
)
from app.core.business import (
    TEMP_BUTTON_LABELS,
    is_coffee_product,
    is_hot_dog_product,
    ordered_temperatures,
    product_flavor_label,
    product_flavors,
    size_label,
    sort_variants,
    sugar_label,
    supports_sugar,
    temp_label,
)
from app.core.config import settings
from app.core.errors import DomainError, require
from app.db import models as m
from app.db.session import SessionFactory
from app.modules import catalog, customers, files, orders, payments
from app.modules import schemas as s
from app.modules.business import contact_phone
from app.modules.common import get

LOG = logging.getLogger(__name__)
router = Router()
_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _user_lock(telegram_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _LOOP_LOCKS.setdefault(loop, {})
    lock = locks.get(telegram_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[telegram_id] = lock
    return lock


def _selection_reset() -> dict[str, Any]:
    return {
        "product_id": None,
        "edit_item": None,
        "edit_version": None,
        "flow_steps": [],
        "flow_index": 0,
        "picked_size": False,
        "picked_temp": False,
        "picked_flavor": False,
        "picked_sugar": False,
        "picked_options": False,
        "option_ids": [],
        "quantity": 1,
    }


async def load_product_bundle(
    db: AsyncSession, product_id: str
) -> tuple[m.Product, m.Category, list[m.Variant], list[m.ProductOption]]:
    product = await get(db, m.Product, product_id)
    category = await get(db, m.Category, product.category_id)
    variants = sort_variants(
        (await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id))).all()
    )
    raw_options = (
        await db.scalars(
            select(m.ProductOption)
            .where(m.ProductOption.active.is_(True))
            .order_by(m.ProductOption.kind, m.ProductOption.name, m.ProductOption.id)
        )
    ).all()
    coffee = is_coffee_product(product, category)
    applicable = [
        opt
        for opt in raw_options
        if product.id in (opt.product_ids or []) or (not opt.product_ids and coffee)
    ]
    return product, category, variants, applicable


def active_steps_for_product(
    product: m.Product,
    category: m.Category,
    variants: Sequence[m.Variant],
    options: Sequence[m.ProductOption],
) -> list[str]:
    steps: list[str] = []
    temps = ordered_temperatures(product.temperatures)
    if is_coffee_product(product, category) or len(temps) > 1:
        steps.append("temp")
    if len(product_flavors(product)) > 1:
        steps.append("flavor")
    if len(variants) > 1:
        steps.append("size")
    if supports_sugar(product, category):
        steps.append("sugar")
    if options:
        steps.append("options")
    steps.append("summary")
    return steps


def describe_variants(
    product: m.Product, category: m.Category | None, variants: Sequence[m.Variant]
) -> list[str]:
    lines: list[str] = []
    if len(variants) > 1:
        if is_hot_dog_product(product):
            lines.append("Narxlar: " + " / ".join(money(v.price) for v in variants))
        else:
            lines.append(
                "O‘lchamlar: "
                + ", ".join(f"{size_label(v.size)} ({money(v.price)})" for v in variants)
            )
    temps = ordered_temperatures(product.temperatures)
    if len(temps) > 1:
        lines.append("Harorat: " + " / ".join(temp_label(t) for t in temps))
    elif is_coffee_product(product, category) and temps:
        lines.append(f"Harorat: {temp_label(temps[0])}")
    flavors = product_flavors(product)
    if len(flavors) > 1:
        lines.append(product_flavor_label(product, plural=True) + ": " + " / ".join(flavors))
    return lines


def _format_price_header(variants: Sequence[m.Variant]) -> str:
    if not variants:
        return "Narxi belgilanmagan"
    if len(variants) == 1:
        return money(variants[0].price)
    prices = [v.price for v in variants]
    low, high = min(prices), max(prices)
    if low == high:
        return money(low)
    return f"{money(low).removesuffix(' so‘m')} – {money(high)}"


def render_customization_step(
    product: m.Product,
    category: m.Category,
    variants: Sequence[m.Variant],
    options: Sequence[m.ProductOption],
    data: dict[str, Any],
    *,
    favorite: bool = False,
) -> tuple[str, list[list[tuple[str, str]]]]:
    steps = list(data.get("flow_steps") or active_steps_for_product(product, category, variants, options))
    idx = max(0, min(len(steps) - 1, int(data.get("flow_index", 0))))
    step = steps[idx]

    temps = ordered_temperatures(product.temperatures)
    chosen_size = data.get("size") or variants[0].size
    variant = next((v for v in variants if v.size == chosen_size), variants[0])
    chosen_temp = data.get("temperature") or temps[0]
    if chosen_temp not in temps:
        chosen_temp = temps[0]
    flavors = product_flavors(product)
    chosen_flavor = data.get("flavor") or flavors[0]
    if chosen_flavor not in flavors:
        chosen_flavor = flavors[0]
    chosen_sugar = data.get("sugar", product.sugar_levels[0])
    if chosen_sugar not in product.sugar_levels:
        chosen_sugar = product.sugar_levels[0]
    selected_option_ids = [oid for oid in data.get("option_ids", []) if any(o.id == oid for o in options)]
    selected_options = [o for o in options if o.id in selected_option_ids]
    unit_price = variant.price + sum(o.price for o in selected_options)
    qty = max(1, min(99, int(data.get("quantity", 1))))
    coffee = is_coffee_product(product, category)

    header = (
        f"<b>{product_emoji(product.name)} {escape(product.name)}</b>"
        f"\n💰 {escape(_format_price_header(variants) if step in {'temp', 'flavor', 'size'} else money(unit_price))}"
    )
    if product.description:
        header += f"\n\n{escape(product.description)}"

    if step == "temp":
        if coffee:
            prompt = "☕ Kofeni qanday haroratda xohlaysiz?"
            if len(temps) == 1:
                restriction = (
                    "issiq holda" if temps[0] == "HOT" else "sovuq (muzli) holda"
                )
                prompt += (
                    f"\n<i>ℹ️ Retsept bo‘yicha ushbu kofe faqat {restriction} tayyorlanadi.</i>"
                )
        else:
            prompt = "🌡 Haroratni tanlang:"
        rows: list[list[tuple[str, str]]] = [
            [(TEMP_BUTTON_LABELS.get(t, temp_label(t)), f"temp:{t}")] for t in temps
        ]
        rows.append([("⬅️ Orqaga", "stepback")])
        return f"{header}\n\n{prompt}", rows

    if step == "flavor":
        rows = [[
            ("🥖 " + flavor if is_hot_dog_product(product) else flavor, f"flavor:{index}")
        ] for index, flavor in enumerate(flavors)]
        rows.append([("⬅️ Orqaga", "stepback")])
        prompt = (
            "🥖 Non turini tanlang:"
            if is_hot_dog_product(product)
            else "🍯 Ta’mini tanlang:"
        )
        return f"{header}\n\n{prompt}", rows

    if step == "size":
        rows = [
            [
                (
                    f"💵 {money(v.price)}"
                    if is_hot_dog_product(product)
                    else f"{size_label(v.size)} — {money(v.price)}",
                    f"size:{v.size}",
                )
            ]
            for v in variants
        ]
        rows.append([("⬅️ Orqaga", "stepback")])
        prompt = "💰 Narxni tanlang:" if is_hot_dog_product(product) else "🥤 Hajmini tanlang:"
        return f"{header}\n\n{prompt}", rows

    if step == "sugar":
        sugar_buttons = [(sugar_label(level), f"sugar:{level}") for level in product.sugar_levels]
        rows = [sugar_buttons[i : i + 2] for i in range(0, len(sugar_buttons), 2)]
        rows.append([("⬅️ Orqaga", "stepback")])
        return f"{header}\n\n🍬 Shakar miqdorini tanlang:", rows

    if step == "options":
        rows = []
        for opt in options:
            prefix = "✓ " if opt.id in selected_option_ids else ""
            rows.append([(f"{prefix}{opt.name} (+{money(opt.price)})", f"option:{opt.id}")])
        rows.append([("✅ Davom etish", "optdone")])
        rows.append([("⬅️ Orqaga", "stepback")])
        return f"{header}\n\n✨ Qo‘shimchalarni tanlang (ixtiyoriy):", rows

    # step == "summary"
    line_total = unit_price * qty
    summary_lines = [f"{product_emoji(product.name)} Mahsulot: <b>{escape(product.name)}</b>"]
    if "temp" in steps:
        summary_lines.append(
            f"🌡 Harorat: {escape(TEMP_BUTTON_LABELS.get(chosen_temp, temp_label(chosen_temp)))}"
        )
    if "flavor" in steps or len(flavors) > 1:
        label = product_flavor_label(product)
        emoji = "🥖" if is_hot_dog_product(product) else "🍯"
        summary_lines.append(f"{emoji} {label}: {escape(chosen_flavor)}")
    if "size" in steps or coffee:
        if is_hot_dog_product(product):
            summary_lines.append(f"💵 Narx: {money(variant.price)}")
        else:
            summary_lines.append(f"🥤 Hajm: {escape(size_label(variant.size))}")
    if "sugar" in steps:
        summary_lines.append(f"🍬 Shakar: {escape(sugar_label(chosen_sugar))}")
    if "options" in steps:
        addons_text = (
            escape(", ".join(f"{o.name} (+{money(o.price)})" for o in selected_options))
            if selected_options
            else "Yo‘q"
        )
        summary_lines.append(f"➕ Qo‘shimchalar: {addons_text}")
    summary_lines.append(f"🔢 Miqdor: {qty} dona")
    summary_lines.append(f"💰 Narxi: <b>{money(line_total)}</b>")
    if product.description:
        summary_lines.extend(["", f"<i>{escape(product.description)}</i>"])

    submit_label = "✅ Saqlash" if data.get("edit_item") else "🛒 Savatga qo‘shish"
    rows = [
        [("−", "pickqty:-1"), (f"{qty} dona", "pickqty:0"), ("+", "pickqty:1")],
        [(submit_label, "add")],
        [("Sevimlilardan olish" if favorite else "Sevimlilarga qo‘shish", "fav:" + product.id)],
        [("⬅️ Orqaga", "stepback")],
    ]
    return "\n".join(summary_lines), rows


async def show_branches(message: Message) -> None:
    async with SessionFactory() as db:
        branches = (
            await db.scalars(select(m.Branch).where(m.Branch.active.is_(True)).order_by(m.Branch.name))
        ).all()
    await message.answer(
        "📍 Qaysi filialdan buyurtma beramiz?\n\nSizga qulay filialni tanlang 👇"
        if branches
        else "📍 Hozircha faol filial yo‘q",
        reply_markup=inline([[(b.name, "branch:" + b.id)] for b in branches]),
    )


async def show_products(message: Message, branch_id: str | None = None, page: int = 0) -> None:
    page_size = 30
    async with SessionFactory() as db:
        stmt = (
            select(m.Product)
            .join(m.Category, m.Category.id == m.Product.category_id)
            .where(
                m.Product.menu_visible.is_(True),
                m.Category.active.is_(True),
            )
        )
        if branch_id:
            stmt = stmt.where(
                ~m.Product.id.in_(
                    select(m.ProductAvailability.product_id).where(
                        m.ProductAvailability.branch_id == branch_id,
                        m.ProductAvailability.available.is_(False),
                    )
                )
            )
        products = (
            await db.scalars(
                stmt.order_by(m.Product.sort_order.asc(), m.Product.name.asc(), m.Product.id.asc())
                .offset(page * page_size)
                .limit(page_size + 1)
            )
        ).all()
    rows = [[(product_button_label(p.name), "product:" + p.id)] for p in products[:page_size]]
    nav: list[tuple[str, str]] = []
    if page > 0:
        nav.append(("Oldingi", f"menupage:{page - 1}"))
    if len(products) > page_size:
        nav.append(("Keyingi", f"menupage:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("Filial", "branches"), ("Savat", "cart")])
    text = (
        "☕ COFFEEUP menyusi\n\nKayfiyatingizga mos mahsulotni tanlang 👇"
        if products
        else "☕ Hozircha buyurtma uchun mahsulotlar mavjud emas"
    )
    await message.answer(text, reply_markup=inline(rows))


async def show_cart(message: Message, telegram_id: int, name: str) -> None:
    async with SessionFactory.begin() as db:
        user = await customer(db, telegram_id, name)
        await customers.cart(db, user, True)
        cart = await customers.cart_out(db, user)
        for item in cart["items"]:
            await customers.reconcile_cart_item(db, item)
        rows: list[list[tuple[str, str]]] = []
        lines: list[str] = ["🛒 <b>SIZNING SAVATINGIZ</b>", ""]
        subtotal = 0
        has_invalid = False
        for item in cart["items"]:
            product = await get(db, m.Product, item.product_id)
            category = await get(db, m.Category, product.category_id)
            variant = await db.scalar(
                select(m.Variant).where(m.Variant.product_id == product.id, m.Variant.size == item.size)
            )
            all_variants = (
                await db.scalars(select(m.Variant.id).where(m.Variant.product_id == product.id))
            ).all()
            valid = product.active and category.active and variant is not None and variant.price > 0
            if not valid:
                has_invalid = True
                lines.append(
                    f"⚠️ <b>{escape(product.name)}</b> × {item.quantity} — narx/holat yangilangan (olib tashlang)"
                )
                rows.append([("O‘chirish", "remove:" + item.id)])
                continue
            assert variant is not None
            opts: list[m.ProductOption] = []
            for oid in item.option_ids:
                opt = await db.get(m.ProductOption, oid)
                if opt is None or not opt.active or (opt.product_ids and product.id not in opt.product_ids):
                    valid = False
                    break
                opts.append(opt)
            if not valid:
                has_invalid = True
                lines.append(
                    f"⚠️ <b>{escape(product.name)}</b> × {item.quantity} — qo‘shimcha o‘zgargan (olib tashlang)"
                )
                rows.append([("O‘chirish", "remove:" + item.id)])
                continue
            unit_price = variant.price + sum(o.price for o in opts)
            line_total = unit_price * item.quantity
            subtotal += line_total
            details: list[str] = []
            coffee = is_coffee_product(product, category)
            flavors = product_flavors(product)
            if coffee or len(product.temperatures) > 1:
                details.append(TEMP_BUTTON_LABELS.get(item.temperature, temp_label(item.temperature)))
            if len(flavors) > 1 or item.flavor != "Klassik":
                details.append(
                    f"{product_flavor_label(product)}: {item.flavor}"
                    if is_hot_dog_product(product)
                    else item.flavor
                )
            if len(all_variants) > 1 or coffee:
                details.append(
                    money(variant.price)
                    if is_hot_dog_product(product)
                    else size_label(item.size)
                )
            if supports_sugar(product, category):
                details.append(f"Shakar: {sugar_label(item.sugar)}")
            if opts:
                details.append("Qo‘shimcha: " + ", ".join(o.name for o in opts))
            config_text = f" ({escape(', '.join(details))})" if details else ""
            lines.append(
                f"{product_emoji(product.name)} <b>{escape(product.name)}</b>{config_text}"
                f" × {item.quantity} — <b>{money(line_total)}</b>"
            )
            rows.append(
                [
                    ("−", "qty:" + item.id + ":-1"),
                    ("+", "qty:" + item.id + ":1"),
                    ("Tahrir", "edit:" + item.id),
                    ("O‘chirish", "remove:" + item.id),
                ]
            )
        if cart["items"]:
            if not has_invalid:
                surcharge = 10000
                total = subtotal + surcharge
                lines.extend(
                    [
                        "",
                        f"☕ Mahsulotlar: {money(subtotal)}",
                        f"📦 Buyurtma ustamasi: {money(surcharge)}",
                        "🚚 Yetkazib berish: BEPUL",
                        "",
                        f"💰 <b>JAMI: {money(total)}</b>",
                        "",
                        "Promokod: /promo KOD · Bonus: /bonus SUMMA",
                    ]
                )
                rows.append([("✅ Buyurtma berish", "checkout")])
            else:
                lines.extend(["", "Davom etishdan oldin nofaol mahsulotni savatdan olib tashlang."])
            rows.append([("☕ Yana mahsulot tanlash", "menu"), ("🗑️ Savatni tozalash", "clearcart")])
        else:
            lines.extend(
                [
                    "Hali ichimlik tanlamadingiz.",
                    "☕ Menyudan sevimli mahsulotingizni qo‘shing!",
                ]
            )
            rows.append([("☕ Kofe tanlash", "menu")])
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=inline(rows))


async def _send_checkout_quote(
    message: Message,
    state: FSMContext,
    body: s.Checkout,
    quote: s.Quote,
    *,
    heading: str = "🛒 <b>BUYURTMANGIZ</b>",
    show_cart_button: bool = False,
) -> None:
    """Persist frozen checkout payload and display itemized totals to confirm."""
    item_lines = []
    for item in quote.items:
        variant_label = (
            money(item.unit_price)
            if is_hot_dog_product(item.name)
            else size_label(item.size)
        )
        item_lines.append(
            f"• {escape(item.name)} × {item.quantity} "
            f"({escape(variant_label)}, {escape(temp_label(item.temperature))}) — "
            f"{money(item.unit_price * item.quantity)}"
        )
    await state.update_data(
        expected_total=quote.total,
        checkout_payload={**body.model_dump(mode="json"), "expected_total": quote.total},
        checkout_key=secrets.token_urlsafe(24),
    )
    rows: list[list[tuple[str, str]]] = [[("✅ Buyurtmani tasdiqlash", "confirm")]]
    if show_cart_button:
        rows.append([("🛒 Savatni ko‘rish", "cart"), ("⬅️ Orqaga", "checkout")])
    else:
        rows.append([("⬅️ Orqaga", "checkout")])
    await message.answer(
        f"{heading}\n\n"
        + "\n".join(item_lines)
        + f"\n\n☕ Mahsulotlar: {money(quote.subtotal)}"
        + f"\n📦 Buyurtma ustamasi: {money(quote.order_surcharge)}"
        + "\n🚚 Yetkazib berish: BEPUL"
        + f"\n🏷 Chegirma: {money(quote.discount)}"
        + f"\n🎁 Bonus: {money(quote.bonus_spent)}"
        + f"\n\n💰 <b>Jami: {money(quote.total)}</b>",
        parse_mode="HTML",
        reply_markup=inline(rows),
    )


async def _show_pre_payment_summary(
    message: Message,
    state: FSMContext,
    sender_id: int,
    sender_name: str,
) -> s.Quote:
    data = await state.get_data()
    async with SessionFactory.begin() as db:
        user = await customer(db, sender_id, sender_name)
        body = await checkout_body(db, user, {**data, "payment_method": "CASH"})
        quote = await orders.price(db, user, body)
    item_lines = []
    for item in quote.items:
        variant = (
            escape(money(item.unit_price))
            if is_hot_dog_product(item.name)
            else f"{escape(size_label(item.size))}" if item.size else ""
        )
        item_lines.append(
            f"{product_emoji(item.name)} {escape(item.name)}"
            + (f" — {variant}" if variant else "")
            + f"\n{money(item.unit_price)} × {item.quantity} = {money(item.unit_price * item.quantity)}"
        )
    location_text = (
        "Lokatsiya tasdiqlandi"
        if data.get("fulfillment") == "DELIVERY" and data.get("address", {}).get("latitude") is not None
        else "Manzil tasdiqlandi"
        if data.get("fulfillment") == "DELIVERY"
        else "Olib ketish"
    )
    await state.update_data(
        expected_total=quote.total,
        checkout_payload={**body.model_dump(mode="json"), "expected_total": quote.total},
    )
    await message.answer(
        "🧾 <b>BUYURTMANGIZ HISOB-KITOBI</b>\n\n"
        + "\n\n".join(item_lines)
        + "\n\n━━━━━━━━━━━━━━━━━━"
        + f"\n🛒 Mahsulotlar jami: {money(quote.subtotal)}"
        + f"\n📦 Buyurtma ustamasi: {money(quote.order_surcharge)}"
        + "\n🛵 Yetkazib berish: BEPUL"
        + (f"\n🏷 Chegirma: {money(quote.discount)}" if quote.discount else "")
        + (f"\n🎁 Bonus: {money(quote.bonus_spent)}" if quote.bonus_spent else "")
        + f"\n\n💰 <b>JAMI TO‘LOV: {money(quote.total)}</b>"
        + f"\n\n📍 Buyurtma turi: {location_text}"
        + "\n\n👇 To‘lov usulini tanlang:",
        parse_mode="HTML",
    )
    await payment_choices(message, state)
    return quote


async def payment_choices(message: Message, state: FSMContext) -> None:
    async with SessionFactory() as db:
        settings_rows = (
            await db.scalars(
                select(m.PaymentSetting).where(
                    m.PaymentSetting.active.is_(True),
                    m.PaymentSetting.method == "CARD_TRANSFER",
                )
            )
        ).all()
    settings_rows = [
        setting
        for setting in settings_rows
        if bool(setting.card_number) and bool(setting.recipient.strip())
    ]
    rows = [[("💵 Naqd pul", "pay:CASH")]]
    rows += [
        [
            (
                "💳 Onlayn to‘lov",
                "pay:CARD_TRANSFER",
            )
        ]
        for p in settings_rows
    ]
    rows.append([("⬅️ Orqaga", "checkout")])
    await state.set_state(None)
    await message.answer(
        "To‘lov usulini tanlang. O‘tkazmalarni operator qo‘lda tekshiradi.",
        reply_markup=inline(rows),
    )


async def send_card_payment_instructions(
    message: Message,
    destination: dict[str, Any],
    amount: int,
) -> None:
    card_number = str(destination.get("card_number", ""))
    recipient = str(destination.get("recipient", "")).strip()
    require(
        len(card_number) == 16
        and card_number.isascii()
        and card_number.isdigit()
        and bool(recipient),
        "PAYMENT_UNAVAILABLE",
        "Onlayn to‘lov rekvizitlari sozlanmagan. Operator bilan bog‘laning",
        409,
    )
    formatted_card = " ".join(card_number[index : index + 4] for index in range(0, 16, 4))
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Karta raqamini nusxalash",
                    copy_text=CopyTextButton(text=card_number),
                )
            ],
            [InlineKeyboardButton(text="⬅️ Orqaga", callback_data="orderpage:0")],
        ]
    )
    await message.answer(
        "💳 <b>ONLAYN TO‘LOV</b>\n\n"
        "Quyidagi karta raqamiga buyurtma summasini o‘tkazing.\n\n"
        f"💳 Karta: <code>{escape(formatted_card)}</code>\n\n"
        f"👤 Karta egasi: {escape(recipient)}\n\n"
        f"💰 To‘lov summasi: {money(amount)}\n\n"
        "📸 To‘lovni amalga oshirganingizdan so‘ng chekni rasm yoki fayl ko‘rinishida yuboring.\n\n"
        "⚠️ To‘lovingiz admin tomonidan tekshiriladi.",
        parse_mode="HTML",
        reply_markup=markup,
    )


async def checkout_body(db: AsyncSession, user: m.User, data: dict[str, Any]) -> s.Checkout:
    cart = await customers.cart_out(db, user)
    return s.Checkout(
        branch_id=data["branch_id"],
        fulfillment=data["fulfillment"],
        payment_method=data["payment_method"],
        address=data.get("address"),
        promo_code=data.get("promo_code"),
        bonus_spend=data.get("bonus_spend", 0),
        items=[s.CartItemIn.model_validate(i) for i in cart["items"]],
        notes=data.get("notes", ""),
        expected_total=data.get("expected_total"),
    )


async def show_orders(message: Message, telegram_id: int, name: str, page: int = 0) -> None:
    async with SessionFactory.begin() as db:
        user = await customer(db, telegram_id, name)
        entities = (
            await db.scalars(
                orders.visible_orders(user)
                .order_by(m.Order.created_at.desc())
                .offset(page * 10)
                .limit(11)
            )
        ).all()
        texts, rows = [], []
        for entity in entities[:10]:
            texts.append(f"{entity.number}: {entity.status} — {entity.total} UZS")
            payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == entity.id))
            if (
                payment
                and payment.method != "CASH"
                and payment.status in {"UNPAID", "REJECTED"}
                and entity.status not in {"CANCELLED", "COMPLETED"}
            ):
                rows.append([("To‘lov / chek: " + entity.number, "receipt:" + payment.id)])
            if entity.status == "NEW":
                rows.append([("Bekor: " + entity.number, "cancel:" + entity.id)])
            if entity.status == "COMPLETED":
                rows.append([("Baho: " + entity.number, "review:" + entity.id)])
            rows.append([("Takrorlash: " + entity.number, "repeat:" + entity.id)])
        if len(entities) > 10:
            rows.append([("Keyingi", "orderpage:" + str(page + 1))])
        phone = await contact_phone(db)
    await answer_with_contact(
        message, "\n".join(texts) or "Buyurtmalar yo‘q", phone, reply_markup=inline(rows)
    )


@router.message()
async def on_message(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.from_user is None or message.chat.type != "private":
        return
    sender = message.from_user
    text = normalize_menu_text((message.text or "").strip())
    try:
        data = await state.get_data()
        current = await state.get_state()
        if text in {"Bekor qilish", "Orqaga", "Bosh menyu", "/cancel"}:
            await state.clear()
            await message.answer(
                "🏠 Bosh menyu\n\nBugun nima buyurtma qilamiz? ☕", reply_markup=MENU
            )
        elif text.startswith("/start"):
            referral = text.split("ref_", 1)[1] if "ref_" in text else None
            async with SessionFactory.begin() as db:
                await customer(db, sender.id, sender.full_name, referral)
            await state.clear()
            await message.answer(
                "☕ COFFEEUP ga xush kelibsiz!\n\nSevimli kofengiz — bir necha tugma narida.\nIchimlikni tanlang, didingizga moslang va buyurtma bering.\n\n👇 Boshlash uchun «☕ Kofe buyurtma qilish» ni bosing.",
                reply_markup=MENU,
            )
        elif text in {"Aloqa", "/contact"}:
            async with SessionFactory() as db:
                phone = await contact_phone(db)
            await answer_with_contact(
                message,
                "☕ COFFEEUP | ALOQA\n\nSavolingiz bormi? Biz bilan bog‘laning.\n💬 «Operator bilan aloqa» orqali ham yozishingiz mumkin.",
                phone,
                reply_markup=MENU,
            )
        elif message.contact:
            require(
                message.contact.user_id == sender.id,
                "OWN_CONTACT_REQUIRED",
                "O‘z telefon raqamingizni yuboring",
            )
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                user.phone = "+" + message.contact.phone_number.lstrip("+")
                user.version += 1
            await message.answer(
                "Telefon saqlandi. Savatdan buyurtmani davom ettiring.", reply_markup=MENU
            )
        elif message.photo or message.document:
            require(
                current == "receipt" and bool(data.get("payment_id")),
                "SELECT_PAYMENT",
                "Buyurtmalarim bo‘limida chek yuborishni tanlang",
            )
            media = message.photo[-1] if message.photo else message.document
            assert media is not None
            require(
                media.file_size is not None and media.file_size <= files.MAX_BYTES,
                "UPLOAD_TOO_LARGE",
                "Fayl 8 MiB dan katta",
            )
            buf = io.BytesIO()
            await bot.download(media.file_id, destination=buf)
            buf.seek(0)
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await payments.upload(
                    db, user, data["payment_id"], UploadFile(buf, filename="telegram-upload")
                )
            await state.set_state(None)
        elif current == "address" and (message.location or text):
            if message.location:
                address = s.AddressIn(
                    latitude=message.location.latitude,
                    longitude=message.location.longitude,
                    label="Telegram GPS",
                )
            else:
                parts = [p.strip() for p in text.split("|", 4)] + [""] * 5
                address = s.AddressIn(
                    address=parts[0],
                    landmark=parts[1],
                    entrance=parts[2],
                    apartment=parts[3],
                    instructions=parts[4],
                )
            try:
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    data = await state.get_data()
                    branch = await get(db, m.Branch, data["branch_id"])
                    if address.latitude is not None:
                        orders.validate_delivery_location(branch, address)
                    await customers.execute("addresses", "create", db, user, body=address)
                await state.update_data(address=address.model_dump())
                await _show_pre_payment_summary(message, state, sender.id, sender.full_name)
            except DomainError as exc:
                if exc.code == "OUTSIDE_DELIVERY_AREA":
                    await message.answer(
                        "Yetkazib berish hududidan tashqarida. Boshqa lokatsiya yuboring yoki olib ketishni tanlang.",
                        reply_markup=inline(
                            [
                                [("📍 Qayta lokatsiya yuborish", "fulfill:DELIVERY")],
                                [("🏪 Olib ketishni tanlash", "fulfill:PICKUP")],
                                [("⬅️ Orqaga", "checkout")],
                            ]
                        ),
                    )
                else:
                    raise
        elif current == "support" and text:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await customers.execute("support", "create", db, user, body=s.SupportIn(text=text))
                phone = await contact_phone(db)
            await state.set_state(None)
            await answer_with_contact(
                message, "💬 Murojaat qabul qilindi", phone, reply_markup=MENU
            )
        elif current == "cancel" and text:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await orders.transition(
                    db,
                    user,
                    data["order_id"],
                    "cancel",
                    s.Action(version=data["order_version"], reason=text),
                )
            await state.set_state(None)
            await message.answer("Buyurtma bekor qilindi", reply_markup=MENU)
        elif current == "review" and text:
            parts = text.split(" ", 1)
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await customers.execute(
                    "reviews",
                    "create",
                    db,
                    user,
                    body=s.ReviewIn(
                        order_id=data["order_id"],
                        rating=int(parts[0]),
                        text=parts[1] if len(parts) > 1 else "",
                    ),
                )
            await state.set_state(None)
            await message.answer("Bahongiz qabul qilindi", reply_markup=MENU)
        elif text in {"Buyurtma ber", "Kofe buyurtma qilish", "/menu"}:
            await show_branches(message)
        elif text in {"Mening savatim", "/cart"}:
            await show_cart(message, sender.id, sender.full_name)
        elif text in {"Buyurtmalarim", "/orders"}:
            await show_orders(message, sender.id, sender.full_name)
        elif text in {"Yordam", "Operator bilan aloqa", "/support"}:
            await state.set_state("support")
            async with SessionFactory() as db:
                phone = await contact_phone(db)
            await answer_with_contact(
                message, "💬 Operator bilan aloqa\n\nSavolingizni yozing", phone
            )
        elif text.startswith("/promo "):
            code = text.split(maxsplit=1)[1].upper()
            require(len(code) <= 40, "INVALID_PROMO", "Promokod juda uzun")
            await state.update_data(promo_code=code)
            await message.answer("Promokod yakuniy hisobda tekshiriladi")
        elif text.startswith("/bonus "):
            amount = int(text.split(maxsplit=1)[1])
            require(0 <= amount <= 1_000_000_000, "INVALID_BONUS", "Bonus summasi noto‘g‘ri")
            await state.update_data(bonus_spend=amount)
            await message.answer("Bonus yakuniy hisobda tekshiriladi")
        elif text in {"Sevimlilar", "/favorites"}:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                favorites = await customers.execute("favorites", "list", db, user)
            await message.answer(
                "Sevimli mahsulotlar" if favorites else "Sevimlilar bo‘sh",
                reply_markup=inline([[(item["name"], "product:" + item["id"])] for item in favorites]),
            )
        elif text in {"Aksiyalar", "/promotions"}:
            async with SessionFactory() as db:
                promos = (
                    await db.scalars(
                        select(m.Promo)
                        .where(
                            m.Promo.active.is_(True),
                            m.Promo.expires_at > m.now(),
                            m.Promo.uses < m.Promo.usage_limit,
                        )
                        .order_by(m.Promo.expires_at)
                        .limit(30)
                    )
                ).all()
                reply = "\n".join(
                    f"{p.code}: {p.value}{'%' if p.kind == 'PERCENT' else ' UZS'}; minimum {p.minimum_order} UZS"
                    for p in promos
                )
            await message.answer(reply or "Hozir faol aksiya yo‘q")
        elif text in {"Filiallar", "/branches"}:
            async with SessionFactory() as db:
                branches = (
                    await db.scalars(
                        select(m.Branch).where(m.Branch.active.is_(True)).order_by(m.Branch.name)
                    )
                ).all()
                reply = "\n\n".join(
                    f"{b.name}\n{b.address}\n{b.opens_at}–{b.closes_at}\nhttps://www.google.com/maps/search/?api=1&query={b.latitude},{b.longitude}\nhttps://yandex.com/maps/?pt={b.longitude},{b.latitude}&z=16"
                    for b in branches
                )
            await message.answer(reply[:4000] or "Faol filial yo‘q")
        elif text.startswith("/name "):
            name = text.split(maxsplit=1)[1].strip()
            require(1 <= len(name) <= 120, "INVALID_NAME", "Ism 1–120 belgidan iborat bo‘lsin")
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                user.name = name
                user.version += 1
            await message.answer("Ism saqlandi")
        elif text in {"Profil va bonus", "Profil va bonuslar", "Profilim", "Bonuslarim", "/profile"}:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                me = await bot.get_me()
                reply = f"Ism: {user.name}\nTelefon: {user.phone or 'Ulashilmagan'}\nBonus: {user.bonus_balance} UZS\nTaklif: https://t.me/{me.username}?start=ref_{user.id}\nIsmni o‘zgartirish: /name Ismingiz"
                subscribed = user.marketing_consent
            await message.answer(
                reply,
                reply_markup=inline(
                    [
                        [
                            (
                                "Reklamani o‘chirish" if subscribed else "Reklamaga rozilik berish",
                                "consent:0" if subscribed else "consent:1",
                            )
                        ]
                    ]
                ),
            )
        else:
            await message.answer("Menyudan tanlang", reply_markup=MENU)
    except (DomainError, ValidationError, IntegrityError, ValueError, KeyError) as exc:
        await message.answer(
            exc.message
            if isinstance(exc, DomainError)
            else "Ma’lumotni tekshiring yoki /start orqali qayta boshlang"
        )


async def _start_fulfillment_or_phone(
    message: Message, telegram_id: int, full_name: str
) -> None:
    async with SessionFactory.begin() as db:
        user = await customer(db, telegram_id, full_name)
        phone = user.phone
    if not phone:
        await message.answer(
            "📱 Buyurtma uchun telefon raqamingiz kerak.\nQuyidagi tugma orqali o‘z raqamingizni yuboring 👇",
            reply_markup=CONTACT,
        )
    else:
        await message.answer(
            "🛍 Buyurtmani qanday olasiz?",
            reply_markup=inline(
                [[("Olib ketish", "fulfill:PICKUP"), ("Yetkazib berish", "fulfill:DELIVERY")]]
            ),
        )


@router.callback_query()
async def on_callback(query: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer()
        return
    message, sender = query.message, query.from_user
    raw = query.data or ""
    action, _, value = raw.partition(":")
    answered = False
    try:
        async with _user_lock(sender.id):
            data = await state.get_data()
            if action == "branch":
                async with SessionFactory() as db:
                    branch = await get(db, m.Branch, value)
                    require(branch.active, "BRANCH_CLOSED", "Filial faol emas")
                await state.update_data(branch_id=value, **_selection_reset())
                await show_products(message, branch_id=value)
            elif action == "branches":
                await show_branches(message)
            elif action in {"menu", "menupage", "categories", "category", "page"}:
                await state.update_data(**_selection_reset())
                page_num = max(0, int(value)) if action == "menupage" and value.isdigit() else 0
                await show_products(message, branch_id=data.get("branch_id"), page=page_num)
            elif action in {"product", "edit"}:
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    edit = None
                    if action == "edit":
                        edit = await get(db, m.CartItem, value)
                        cart = await customers.cart(db, user)
                        require(edit.cart_id == cart.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
                        value = edit.product_id
                    product, category, variants, options = await load_product_bundle(db, value)
                    require(
                        (product.menu_visible or product.active) and category.active,
                        "UNAVAILABLE",
                        "Mahsulot faol emas",
                    )
                    branch_id = data.get("branch_id")
                    if branch_id:
                        avail = await db.get(m.ProductAvailability, (product.id, branch_id))
                        require(
                            avail is None or avail.available,
                            "PRODUCT_UNAVAILABLE",
                            "Mahsulot ushbu filialda mavjud emas",
                        )
                    media_path = catalog.resolve_product_image(product)
                    product_id, image_path = product.id, product.image_path
                    orderable = product.active and bool(variants)
                    if edit is not None:
                        require(orderable, "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
                    if not orderable:
                        variant_summary = "\n".join(describe_variants(product, category, variants))
                        variant_block = f"\n{variant_summary}" if variant_summary else ""
                        if product.price_min is not None and product.price_max is not None:
                            range_text = (
                                money(product.price_min)
                                if product.price_min == product.price_max
                                else f"{money(product.price_min).removesuffix(' so‘m')} – {money(product.price_max)}"
                            )
                            price_line = (
                                f"💰 Narxi: {range_text}\n"
                                "⏳ Aniq narx hali tasdiqlanmagan. Hozircha buyurtma berib bo‘lmaydi."
                            )
                        else:
                            price_line = "💰 Narxi tez orada belgilanadi"
                        title = (
                            f"<b>{product_emoji(product.name)} {escape(product.name)}</b>"
                            f"\n{price_line}{variant_block}"
                            f"\n\n{escape(product.description)}"
                        )
                        rows: list[list[tuple[str, str]]] = [
                            [("⬅️ Orqaga", "menu"), ("🛒 Savat", "cart")]
                        ]
                        patch = _selection_reset()
                    else:
                        temps = ordered_temperatures(product.temperatures)
                        flavors = product_flavors(product)
                        steps = active_steps_for_product(product, category, variants, options)
                        default_sugar = 0 if 0 in product.sugar_levels else product.sugar_levels[0]
                        patch = {
                            "product_id": product.id,
                            "size": (
                                edit.size
                                if edit and any(v.size == edit.size for v in variants)
                                else variants[0].size
                            ),
                            "temperature": (
                                edit.temperature
                                if edit and edit.temperature in temps
                                else temps[0]
                            ),
                            "flavor": (
                                edit.flavor
                                if edit and edit.flavor in flavors
                                else flavors[0]
                            ),
                            "sugar": (
                                edit.sugar
                                if edit and edit.sugar in product.sugar_levels
                                else default_sugar
                            ),
                            "option_ids": (
                                [oid for oid in edit.option_ids if any(o.id == oid for o in options)]
                                if edit
                                else []
                            ),
                            "edit_item": edit.id if edit else None,
                            "edit_version": edit.version if edit else None,
                            "quantity": edit.quantity if edit else 1,
                            "flow_steps": steps,
                            "flow_index": 0,
                            "picked_temp": "temp" not in steps,
                            "picked_flavor": "flavor" not in steps,
                            "picked_size": "size" not in steps,
                            "picked_sugar": "sugar" not in steps,
                            "picked_options": "options" not in steps,
                        }
                        favorite = await db.get(m.Favorite, (user.id, product.id))
                        title, rows = render_customization_step(
                            product, category, variants, options, patch, favorite=bool(favorite)
                        )
                await state.update_data(**patch)
                await send_product_card(
                    message,
                    title,
                    inline(rows),
                    media_path,
                    product_id=product_id,
                    image_path=image_path,
                )
            elif action == "fav":
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    exists = await db.get(m.Favorite, (user.id, value))
                    await customers.execute(
                        "favorites", "remove" if exists else "add", db, user, id=value
                    )
                    is_fav = not exists
                    if data.get("product_id") == value:
                        product, category, variants, options = await load_product_bundle(db, value)
                        card_text, card_rows = render_customization_step(
                            product, category, variants, options, data, favorite=is_fav
                        )
                    else:
                        card_text, card_rows = None, None
                await query.answer(
                    "Sevimlilarga qo‘shildi" if is_fav else "Sevimlilardan olib tashlandi"
                )
                answered = True
                if card_text is not None and card_rows is not None:
                    await edit_or_answer_card(message, card_text, inline(card_rows))
                else:
                    await message.answer("Sevimlilar yangilandi")
            elif action in {
                "size",
                "temp",
                "flavor",
                "sugar",
                "option",
                "optdone",
                "pickqty",
                "stepback",
                "add",
            }:
                if action == "stepback" and not data.get("product_id"):
                    await show_products(message, branch_id=data.get("branch_id"))
                    await query.answer()
                    return
                require(
                    bool(data.get("product_id")),
                    "SELECTION_EXPIRED",
                    "Tanlov eskirgan. Menyudan mahsulotni qayta tanlang",
                )
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    product, category, variants, options = await load_product_bundle(
                        db, data["product_id"]
                    )
                    require(product.active and category.active, "UNAVAILABLE", "Mahsulot faol emas")
                    require(bool(variants), "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
                    branch_id = data.get("branch_id")
                    if branch_id:
                        avail = await db.get(m.ProductAvailability, (product.id, branch_id))
                        require(
                            avail is None or avail.available,
                            "PRODUCT_UNAVAILABLE",
                            "Mahsulot ushbu filialda mavjud emas",
                        )

                    steps = list(
                        data.get("flow_steps")
                        or active_steps_for_product(product, category, variants, options)
                    )
                    updated_data = dict(data)
                    updated_data["flow_steps"] = steps
                    current_idx = max(
                        0, min(len(steps) - 1, int(updated_data.get("flow_index", 0)))
                    )

                    def advance_from(step_name: str) -> None:
                        if step_name in steps:
                            updated_data["flow_index"] = min(
                                len(steps) - 1, steps.index(step_name) + 1
                            )
                        else:
                            updated_data["flow_index"] = min(len(steps) - 1, current_idx + 1)

                    exit_to: str | None = None
                    added_to_cart = False

                    if action == "temp":
                        require(
                            value in product.temperatures, "INVALID_TEMPERATURE", "Harorat mavjud emas"
                        )
                        updated_data["temperature"] = value
                        updated_data["picked_temp"] = True
                        advance_from("temp")
                    elif action == "flavor":
                        require(value.isdigit(), "INVALID_FLAVOR", "Ta’m mavjud emas")
                        index = int(value)
                        flavors = product_flavors(product)
                        require(0 <= index < len(flavors), "INVALID_FLAVOR", "Tanlangan variant mavjud emas")
                        updated_data["flavor"] = flavors[index]
                        updated_data["picked_flavor"] = True
                        advance_from("flavor")
                    elif action == "size":
                        require(
                            any(v.size == value for v in variants), "INVALID_SIZE", "Hajm mavjud emas"
                        )
                        updated_data["size"] = value
                        updated_data["picked_size"] = True
                        advance_from("size")
                    elif action == "sugar":
                        require(
                            value.lstrip("-").isdigit(), "INVALID_COMBINATION", "Tanlov noto‘g‘ri"
                        )
                        sugar_val = int(value)
                        require(
                            sugar_val in product.sugar_levels,
                            "INVALID_COMBINATION",
                            "Tanlov noto‘g‘ri",
                        )
                        updated_data["sugar"] = sugar_val
                        updated_data["picked_sugar"] = True
                        advance_from("sugar")
                    elif action == "option":
                        require(
                            any(o.id == value for o in options),
                            "INVALID_OPTION",
                            "Qo‘shimcha mavjud emas",
                        )
                        selected = [
                            oid for oid in updated_data.get("option_ids", []) if any(o.id == oid for o in options)
                        ]
                        if value in selected:
                            selected.remove(value)
                        else:
                            selected.append(value)
                        updated_data["option_ids"] = selected
                        if "options" in steps:
                            updated_data["flow_index"] = steps.index("options")
                    elif action == "optdone":
                        updated_data["picked_options"] = True
                        advance_from("options")
                    elif action == "pickqty":
                        qty_delta = int(value)
                        if qty_delta == 0:
                            await query.answer()
                            return
                        qty = max(1, min(99, int(updated_data.get("quantity", 1)) + qty_delta))
                        updated_data["quantity"] = qty
                        updated_data["flow_index"] = len(steps) - 1
                    elif action == "stepback":
                        if current_idx > 0:
                            updated_data["flow_index"] = current_idx - 1
                        else:
                            exit_to = "cart" if updated_data.get("edit_item") else "menu"
                    elif action == "add":
                        for req_step, flag in (
                            ("temp", "picked_temp"),
                            ("flavor", "picked_flavor"),
                            ("size", "picked_size"),
                            ("sugar", "picked_sugar"),
                        ):
                            if req_step in steps and not updated_data.get(flag):
                                updated_data["flow_index"] = steps.index(req_step)
                                favorite = await db.get(m.Favorite, (user.id, product.id))
                                title, rows = render_customization_step(
                                    product,
                                    category,
                                    variants,
                                    options,
                                    updated_data,
                                    favorite=bool(favorite),
                                )
                                await state.update_data(**updated_data)
                                await edit_or_answer_card(message, title, inline(rows))
                                await query.answer("Avval barcha tanlovlarni belgilang")
                                return
                        chosen_size = updated_data.get("size") or variants[0].size
                        chosen_temp = updated_data.get("temperature") or ordered_temperatures(product.temperatures)[0]
                        chosen_flavor = updated_data.get("flavor") or product_flavors(product)[0]
                        chosen_sugar = updated_data.get(
                            "sugar", 0 if 0 in product.sugar_levels else product.sugar_levels[0]
                        )
                        item_data = {
                            "product_id": updated_data["product_id"],
                            "size": chosen_size,
                            "temperature": chosen_temp,
                            "flavor": chosen_flavor,
                            "sugar": chosen_sugar,
                            "option_ids": [
                                oid
                                for oid in updated_data.get("option_ids", [])
                                if any(o.id == oid for o in options)
                            ],
                            "quantity": max(1, min(99, int(updated_data.get("quantity", 1)))),
                        }
                        if updated_data.get("edit_item"):
                            persisted = await customers.execute(
                                "cart",
                                "update",
                                db,
                                user,
                                id=updated_data["edit_item"],
                                body=s.CartItemPatch(
                                    **item_data, version=updated_data["edit_version"]
                                ),
                            )
                        else:
                            persisted = await customers.execute(
                                "cart", "add", db, user, body=s.CartItemIn(**item_data)
                            )
                        require(
                            bool(persisted.get("items")),
                            "CART_PERSIST_FAILED",
                            "Savatga saqlanmadi. Qayta urinib ko‘ring",
                            500,
                        )
                        added_to_cart = True

                    if exit_to is None and not added_to_cart:
                        favorite = await db.get(m.Favorite, (user.id, product.id))
                        text, rows = render_customization_step(
                            product,
                            category,
                            variants,
                            options,
                            updated_data,
                            favorite=bool(favorite),
                        )

                if exit_to == "menu":
                    await state.update_data(**_selection_reset())
                    await safe_clear_markup(message)
                    await show_products(message, branch_id=data.get("branch_id"))
                elif exit_to == "cart":
                    await state.update_data(**_selection_reset())
                    await safe_clear_markup(message)
                    await show_cart(message, sender.id, sender.full_name)
                elif added_to_cart:
                    await state.update_data(**_selection_reset())
                    await safe_clear_markup(message)
                    confirmation = (
                        "✅ Savatdagi mahsulot yangilandi!"
                        if data.get("edit_item")
                        else "✅ Mahsulot savatga qo'shildi!"
                    )
                    confirm_rows = [
                        [("☕ Yana mahsulot tanlash", "menu")],
                        [("🛒 Savatni ko‘rish", "cart"), ("✅ Buyurtma berish", "checkout")],
                    ]
                    await message.answer(confirmation, reply_markup=inline(confirm_rows))
                else:
                    await state.update_data(**updated_data)
                    await edit_or_answer_card(message, text, inline(rows))
            elif action in {"cart", "qty", "remove", "repeat", "clearcart"}:
                if action == "clearcart" and value != "yes":
                    await message.answer(
                        "🗑️ Savatni tozalashni tasdiqlaysizmi?\nSavatdagi barcha mahsulotlar o‘chiriladi.",
                        reply_markup=inline(
                            [[("✅ Ha, tozalash", "clearcart:yes"), ("⬅️ Orqaga", "cart")]]
                        ),
                    )
                    await query.answer()
                    return
                if action != "cart":
                    async with SessionFactory.begin() as db:
                        user = await customer(db, sender.id, sender.full_name)
                        if action == "repeat":
                            await customers.repeat(db, user, value)
                        elif action == "clearcart":
                            target_cart = await customers.cart(db, user, True)
                            await db.execute(
                                delete(m.CartItem).where(m.CartItem.cart_id == target_cart.id)
                            )
                            target_cart.version += 1
                        else:
                            identity, _, delta_str = value.partition(":")
                            item = await db.get(m.CartItem, identity)
                            if item is None:
                                if action == "remove":
                                    await db.flush()
                                else:
                                    require(False, "NOT_FOUND", "Ma’lumot topilmadi", 404)
                            else:
                                if action == "remove":
                                    await customers.execute(
                                        "cart",
                                        "remove",
                                        db,
                                        user,
                                        id=identity,
                                        body=s.Version(version=item.version),
                                    )
                                else:
                                    delta = int(delta_str)
                                    new_qty = item.quantity + delta
                                    if new_qty <= 0:
                                        await customers.execute(
                                            "cart",
                                            "remove",
                                            db,
                                            user,
                                            id=identity,
                                            body=s.Version(version=item.version),
                                        )
                                    else:
                                        payload = s.CartItemIn.model_validate(item).model_dump()
                                        payload["quantity"] = min(99, new_qty)
                                        await customers.execute(
                                            "cart",
                                            "update",
                                            db,
                                            user,
                                            id=identity,
                                            body=s.CartItemPatch(**payload, version=item.version),
                                        )
                await show_cart(message, sender.id, sender.full_name)
            elif action == "checkout":
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    await customers.cart(db, user, True)
                    cart_data = await customers.cart_out(db, user)
                    require(bool(cart_data["items"]), "EMPTY_CART", "Savatingiz bo‘sh")
                    for cart_item in cart_data["items"]:
                        await customers.reconcile_cart_item(db, cart_item)
                        await customers.validate_item(
                            db, s.CartItemIn.model_validate(cart_item)
                        )
                    branches = (
                        await db.scalars(
                            select(m.Branch)
                            .where(m.Branch.active.is_(True))
                            .order_by(m.Branch.name)
                        )
                    ).all()
                if not data.get("branch_id"):
                    await message.answer(
                        "📍 Buyurtma qaysi filialga yuborilsin?",
                        reply_markup=inline(
                            [[(b.name, "cbranch:" + b.id)] for b in branches]
                            + [[("⬅️ Orqaga", "cart")]]
                        ),
                    )
                else:
                    await _start_fulfillment_or_phone(message, sender.id, sender.full_name)
            elif action == "cbranch":
                async with SessionFactory() as db:
                    branch = await get(db, m.Branch, value)
                    require(branch.active, "BRANCH_CLOSED", "Filial faol emas")
                await state.update_data(branch_id=value)
                await _start_fulfillment_or_phone(message, sender.id, sender.full_name)
            elif action == "fulfill":
                require(value in {"PICKUP", "DELIVERY"}, "INVALID_FULFILLMENT", "Tanlov noto‘g‘ri")
                await state.update_data(fulfillment=value, address=None)
                if value == "PICKUP":
                    await _show_pre_payment_summary(message, state, sender.id, sender.full_name)
                else:
                    await state.set_state("address")
                    async with SessionFactory.begin() as db:
                        user = await customer(db, sender.id, sender.full_name)
                        saved = (
                            await db.scalars(
                                select(m.Address)
                                .where(m.Address.user_id == user.id)
                                .order_by(m.Address.created_at.desc())
                                .limit(10)
                            )
                        ).all()
                    if saved:
                        await message.answer(
                            "Saqlangan manzillar",
                            reply_markup=inline(
                                [[(a.label + ": " + a.address[:50], "saved:" + a.id)] for a in saved]
                            ),
                        )
                    await message.answer(
                        "📍 Qayerga yetkazib beramiz?\n\nJoylashuvingizni yuboring yoki manzilni yozing:\nManzil | mo‘ljal | kirish | xonadon | ko‘rsatma",
                        reply_markup=LOCATION,
                    )
            elif action == "saved":
                try:
                    async with SessionFactory.begin() as db:
                        user = await customer(db, sender.id, sender.full_name)
                        address = await get(db, m.Address, value)
                        require(address.user_id == user.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
                        payload = s.AddressIn.model_validate(address).model_dump()
                        data = await state.get_data()
                        branch = await get(db, m.Branch, data["branch_id"])
                        if payload.get("latitude") is not None:
                            orders.validate_delivery_location(branch, s.AddressIn.model_validate(payload))
                    await state.update_data(address=payload)
                    await _show_pre_payment_summary(message, state, sender.id, sender.full_name)
                except DomainError as exc:
                    if exc.code == "OUTSIDE_DELIVERY_AREA":
                        await message.answer(
                            "Saqlangan manzil yetkazib berish hududidan tashqarida. Boshqa lokatsiya yoki olib ketishni tanlang.",
                            reply_markup=inline(
                                [[("📍 Yangi lokatsiya", "fulfill:DELIVERY")], [("🏪 Olib ketish", "fulfill:PICKUP")]]
                            ),
                        )
                    else:
                        raise
            elif action == "pay":
                require(
                    bool(data.get("branch_id")) and bool(data.get("fulfillment")),
                    "CHECKOUT_RESTART",
                    "Buyurtma ma’lumotlari eskirgan. Savatdan qayta boshlang",
                )
                await state.update_data(payment_method=value, expected_total=None)
                data = await state.get_data()
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    await orders.finance_lock(db)
                    body = await checkout_body(db, user, data)
                    quote = await orders.price(db, user, body)
                await _send_checkout_quote(message, state, body, quote)
            elif action == "confirm":
                require(bool(data.get("checkout_payload")), "QUOTE_EXPIRED", "Hisobni qayta oling")
                try:
                    async with SessionFactory.begin() as db:
                        user = await customer(db, sender.id, sender.full_name)
                        order = await orders.checkout(
                            db, user, s.Checkout(**data["checkout_payload"]), data["checkout_key"]
                        )
                        number, oid = order.number, order.id
                        payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == oid))
                        assert payment is not None
                        pid, transfer = payment.id, payment.method != "CASH"
                        payment_method = payment.method
                        payment_amount = payment.amount
                        payment_destination = dict(payment.destination_snapshot)
                        phone = await contact_phone(db)
                        order_items = (
                            await db.scalars(
                                select(m.OrderItem)
                                .where(m.OrderItem.order_id == oid)
                                .order_by(m.OrderItem.id)
                            )
                        ).all()
                        item_lines = [
                            f"{product_emoji(item.snapshot.get('name', ''))} "
                            f"{escape(item.snapshot.get('name', 'Mahsulot'))}"
                            + (
                                f" — {money(item.unit_price)}"
                                if is_hot_dog_product(item.snapshot.get("name", ""))
                                else f" — {escape(size_label(item.snapshot.get('size', 'M')))}"
                                if item.snapshot.get("size")
                                else ""
                            )
                            + (
                                f" · 🥖 {escape(item.snapshot.get('flavor', 'Non'))}"
                                if is_hot_dog_product(item.snapshot.get("name", ""))
                                else ""
                            )
                            + f" × {item.quantity}"
                            for item in order_items
                        ]
                        payment_label = {
                            "CASH": "Naqd pul",
                            "CARD_TRANSFER": "Karta orqali",
                            "QR_TRANSFER": "QR orqali",
                        }[payment.method]
                        success_text = (
                            "✅ <b>BUYURTMANGIZ QABUL QILINDI!</b>\n\n"
                            f"📦 Buyurtma: #{escape(number)}\n\n"
                            + "\n".join(item_lines)
                            + f"\n\n🛒 Mahsulotlar: {money(order.subtotal)}"
                            + f"\n📦 Ustama: {money(order.order_surcharge)}"
                            + f"\n🛵 Yetkazib berish: {'BEPUL' if order.delivery_fee == 0 else money(order.delivery_fee)}"
                            + f"\n\n💰 <b>Jami to‘lov: {money(order.total)}</b>"
                            + f"\n\n💳 To‘lov usuli: {payment_label}"
                            + f"\n📍 Buyurtma turi: {'Yetkazib berish' if order.fulfillment == 'DELIVERY' else 'Olib ketish'}"
                            + "\n📋 Holati: Operator tasdiqlashi kutilmoqda"
                            + "\n\n🤎 COFFEEUP'ni tanlaganingiz uchun rahmat!"
                        )
                    await state.clear()
                    await safe_clear_markup(message)
                    await message.answer(
                        success_text,
                        parse_mode="HTML",
                        reply_markup=MENU,
                    )
                    if payment_method == "CARD_TRANSFER":
                        await state.update_data(payment_id=pid)
                        await state.set_state("receipt")
                        await answer_with_contact(message, "", phone)
                        await send_card_payment_instructions(
                            message, payment_destination, payment_amount
                        )
                    else:
                        await answer_with_contact(
                            message,
                            "",
                            phone,
                            reply_markup=inline(
                                [[("To‘lov va chek", "receipt:" + pid)]]
                                if transfer
                                else [[("Buyurtmalarim", "orderpage:0")]]
                            ),
                        )
                except DomainError as exc:
                    if exc.code != "PRICE_CHANGED":
                        raise
                    async with SessionFactory.begin() as db:
                        user = await customer(db, sender.id, sender.full_name)
                        await orders.finance_lock(db)
                        body = await checkout_body(db, user, data)
                        quote = await orders.price(db, user, body)
                    await _send_checkout_quote(
                        message,
                        state,
                        body,
                        quote,
                        heading="⚠️ <b>Mahsulot narxi yangilandi! Yangi hisobni tasdiqlang:</b>",
                        show_cart_button=True,
                    )
            elif action == "receipt":
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    payment = await get(db, m.Payment, value)
                    await payments.access(db, user, payment)
                    require(
                        payment.method != "CASH" and payment.status in {"UNPAID", "REJECTED"},
                        "INVALID_PAYMENT_STATE",
                        "Chek talab qilinmaydi",
                    )
                    destination = payment.destination_snapshot
                    text = (
                        f"Aniq summa: {payment.amount} UZS\n"
                        f"Qabul qiluvchi: {destination.get('recipient', '')}\n"
                        f"Karta: {destination.get('card_number', '')}\n"
                        "Mustaqil to‘lang, keyin haqiqiy JPEG/PNG yoki PDF chekni yuboring (8 MiB gacha). Operator kelgan mablag‘ni tekshiradi."
                    )
                    qr = destination.get("qr_path")
                    phone = await contact_phone(db)
                await state.update_data(payment_id=value)
                await state.set_state("receipt")
                if payment.method == "CARD_TRANSFER":
                    await answer_with_contact(message, "", phone)
                    await send_card_payment_instructions(message, destination, payment.amount)
                else:
                    await answer_with_contact(message, text, phone)
                if qr:
                    qr_file = files.try_resolve(qr)
                    if qr_file is None:
                        LOG.warning(
                            "Payment QR file unavailable payment_id=%s qr_path=%r storage_path=%s",
                            value,
                            qr,
                            settings().storage_path,
                        )
                    else:
                        try:
                            await message.answer_document(
                                FSInputFile(qr_file),
                                caption="QR faylini saqlab, bank ilovasida ochishingiz mumkin",
                            )
                        except (TelegramAPIError, OSError) as exc:
                            LOG.warning(
                                "Telegram QR send failed payment_id=%s qr_path=%r error_type=%s error=%s",
                                value,
                                qr,
                                type(exc).__name__,
                                exc,
                            )
            elif action in {"cancel", "review"}:
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    order = await get(db, m.Order, value)
                    await orders.access(db, user, order)
                    version = order.version
                await state.update_data(order_id=value, order_version=version)
                await state.set_state(action)
                await message.answer(
                    "Bekor qilish sababini yozing"
                    if action == "cancel"
                    else "1–5 baho va izoh yozing. Masalan: 5 Juda yaxshi"
                )
            elif action == "orderpage":
                await show_orders(message, sender.id, sender.full_name, max(0, int(value)))
            elif action == "consent":
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    user.marketing_consent = value == "1"
                    user.version += 1
                await message.answer("Reklama roziligi yangilandi")
            else:
                require(False, "INVALID_ACTION", "Tanlov eskirgan. Menyudan qayta boshlang")
        if not answered:
            await query.answer()
    except (DomainError, ValidationError, IntegrityError, ValueError, KeyError) as exc:
        LOG.warning(
            "Bot callback failed action=%s value=%s error_type=%s detail=%s",
            action,
            value,
            type(exc).__name__,
            exc,
        )
        err_text = (
            exc.message
            if isinstance(exc, DomainError)
            else "Tanlovni qayta tekshiring yoki /start orqali boshlang"
        )
        if not answered:
            try:
                await query.answer()
            except TelegramAPIError:
                pass
        await message.answer(err_text)
    except Exception:
        LOG.exception("Unexpected bot callback error action=%s value=%s", action, value)
        if not answered:
            try:
                await query.answer()
            except TelegramAPIError:
                pass
        await message.answer("Ichki xatolik yuz berdi. /start orqali qayta urinib ko‘ring")
