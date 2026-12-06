"""Telegram transport: collect choices, call the same application services as HTTP."""
import io
import logging
import secrets
from collections.abc import Sequence
from html import escape
from typing import Any

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    Message,
)
from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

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
    send_product_card,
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


async def show_branches(message: Message) -> None:
    async with SessionFactory() as db:
        branches = (await db.scalars(select(m.Branch).where(m.Branch.active.is_(True)).order_by(m.Branch.name))).all()
    await message.answer("📍 Qaysi filialdan buyurtma beramiz?\n\nSizga qulay filialni tanlang 👇" if branches else "📍 Hozircha faol filial yo‘q", reply_markup=inline([[(b.name, "branch:"+b.id)] for b in branches]))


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


def ordered_temperatures(temperatures: Sequence[str]) -> list[str]:
    preferred = [t for t in ("COLD", "HOT") if t in temperatures]
    return preferred + [t for t in temperatures if t not in preferred]


def describe_variants(product: m.Product, variants: Sequence[m.Variant]) -> list[str]:
    lines: list[str] = []
    sizes = {"S": "Kichik", "M": "O‘rtacha", "L": "Katta", "U": "Bir porsiya"}
    if len(variants) > 1:
        lines.append("O‘lchamlar: " + ", ".join(f"{sizes.get(v.size, v.size)} ({money(v.price)})" for v in variants))
    temps = ordered_temperatures(product.temperatures)
    if len(temps) > 1:
        labels = {"COLD": "Muzli", "HOT": "Issiq"}
        lines.append("Variantlar: " + " / ".join(labels.get(t, t) for t in temps))
    elif len(product.flavors) > 1:
        lines.append("Variantlar: " + " / ".join(product.flavors))
    return lines


def next_variant_step(
    product: m.Product,
    variants: Sequence[m.Variant],
    data: dict[str, Any],
) -> tuple[str, list[list[tuple[str, str]]]] | None:
    sizes = {"S": "Kichik", "M": "O‘rtacha", "L": "Katta", "U": "Bir porsiya"}
    if len(variants) > 1 and not data.get("picked_size"):
        rows = [[(f"{sizes.get(v.size, v.size)} · {v.size} — {money(v.price)}", "size:" + v.size)] for v in variants]
        return "🥤 O‘lchamni tanlang:", rows
    temps = ordered_temperatures(product.temperatures)
    if len(temps) > 1 and not data.get("picked_temp"):
        labels = {"COLD": "Muzli", "HOT": "Issiq"}
        rows = [[(labels.get(t, t), "temp:" + t)] for t in temps]
        return "🌡 Variantni tanlang:", rows
    if len(product.flavors) > 1 and not data.get("picked_flavor"):
        rows = [[(flavor, f"flavor:{index}")] for index, flavor in enumerate(product.flavors)]
        return "✨ Variantni tanlang:", rows
    return None


def quantity_controls(
    product: m.Product,
    variants: Sequence[m.Variant],
    data: dict[str, Any],
) -> tuple[str, list[list[tuple[str, str]]]]:
    qty = max(1, min(99, int(data.get("quantity", 1))))
    chosen_size = data.get("size") or variants[0].size
    variant = next((v for v in variants if v.size == chosen_size), variants[0])
    chosen_temp = data.get("temperature") or product.temperatures[0]
    chosen_flavor = data.get("flavor") or product.flavors[0]
    chosen_bits: list[str] = []
    if len(variants) > 1:
        chosen_bits.append(variant.size)
    if len(product.temperatures) > 1:
        chosen_bits.append("Muzli" if chosen_temp == "COLD" else "Issiq")
    if len(product.flavors) > 1:
        chosen_bits.append(chosen_flavor)
    details = f"\nVariant: {escape(', '.join(chosen_bits))}" if chosen_bits else ""
    text = (
        f"<b>{product_emoji(product.name)} {escape(product.name)}</b>{details}"
        f"\n💰 Narxi: {money(variant.price)}"
        f"\n\n{escape(product.description)}"
        f"\n\n📦 Miqdorni tanlang: <b>{qty} ta — {money(variant.price * qty)}</b>"
    )
    rows: list[list[tuple[str, str]]] = [
        [("−", "pickqty:-1"), (f"{qty} ta · {money(variant.price * qty)}", "pickqty:0"), ("+", "pickqty:1")],
        [("Savatga qo‘shish", "add")],
        [("Orqaga", "menu"), ("Savat", "cart")],
    ]
    return text, rows


async def show_cart(message: Message, telegram_id: int, name: str) -> None:
    async with SessionFactory.begin() as db:
        user = await customer(db, telegram_id, name)
        cart = await customers.cart_out(db, user)
        rows = []
        text = ["🛒 Sizning savatingiz", ""]
        for item in cart["items"]:
            product = await get(db, m.Product, item.product_id)
            text.append(f"☕ {product.name} · {item.size} × {item.quantity}")
            rows.append([("−", "qty:"+item.id+":-1"), ("+", "qty:"+item.id+":1"), ("Tahrir", "edit:"+item.id), ("O‘chirish", "remove:"+item.id)])
        if rows:
            rows.append([("Buyurtma berish", "checkout")])
        else:
            text.append("Hali ichimlik tanlamadingiz.\n☕ Menyudan sevimli kofengizni qo‘shing!")
            rows.append([("Kofe tanlash", "menu")])
    await message.answer("\n".join(text)+"\nPromokod: /promo KOD\nBonus sarflash: /bonus SUMMA", reply_markup=inline(rows))


async def payment_choices(message: Message, state: FSMContext) -> None:
    async with SessionFactory() as db:
        settings = (await db.scalars(select(m.PaymentSetting).where(m.PaymentSetting.active.is_(True), m.PaymentSetting.method != "CASH"))).all()
    rows = [[("Naqd pul", "pay:CASH")]]
    rows += [[("Kartaga o‘tkazma" if p.method == "CARD_TRANSFER" else "QR o‘tkazma", "pay:"+p.method)] for p in settings]
    await state.set_state(None)
    await message.answer("To‘lov usulini tanlang. O‘tkazmalarni operator qo‘lda tekshiradi.", reply_markup=inline(rows))


async def checkout_body(db, user, data: dict[str, Any]) -> s.Checkout:
    cart = await customers.cart_out(db, user)
    return s.Checkout(branch_id=data["branch_id"], fulfillment=data["fulfillment"], payment_method=data["payment_method"], address=data.get("address"), promo_code=data.get("promo_code"), bonus_spend=data.get("bonus_spend", 0), items=[s.CartItemIn.model_validate(i) for i in cart["items"]], notes=data.get("notes", ""), expected_total=data.get("expected_total"))


async def show_orders(message: Message, telegram_id: int, name: str, page: int = 0) -> None:
    async with SessionFactory.begin() as db:
        user = await customer(db, telegram_id, name)
        entities = (await db.scalars(orders.visible_orders(user).order_by(m.Order.created_at.desc()).offset(page*10).limit(11))).all()
        texts, rows = [], []
        for entity in entities[:10]:
            texts.append(f"{entity.number}: {entity.status} — {entity.total} UZS")
            payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == entity.id))
            if payment and payment.method != "CASH" and payment.status in {"UNPAID", "REJECTED"} and entity.status not in {"CANCELLED", "COMPLETED"}:
                rows.append([("To‘lov / chek: "+entity.number, "receipt:"+payment.id)])
            if entity.status == "NEW":
                rows.append([("Bekor: "+entity.number, "cancel:"+entity.id)])
            if entity.status == "COMPLETED":
                rows.append([("Baho: "+entity.number, "review:"+entity.id)])
            rows.append([("Takrorlash: "+entity.number, "repeat:"+entity.id)])
        if len(entities) > 10:
            rows.append([("Keyingi", "orderpage:"+str(page+1))])
        phone = await contact_phone(db)
    await answer_with_contact(message, "\n".join(texts) or "Buyurtmalar yo‘q", phone, reply_markup=inline(rows))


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
            await message.answer("🏠 Bosh menyu\n\nBugun nima buyurtma qilamiz? ☕", reply_markup=MENU)
        elif text.startswith("/start"):
            referral = text.split("ref_", 1)[1] if "ref_" in text else None
            async with SessionFactory.begin() as db:
                await customer(db, sender.id, sender.full_name, referral)
            await state.clear()
            await message.answer("☕ COFFEEUP ga xush kelibsiz!\n\nSevimli kofengiz — bir necha tugma narida.\nIchimlikni tanlang, didingizga moslang va buyurtma bering.\n\n👇 Boshlash uchun «☕ Kofe buyurtma qilish» ni bosing.", reply_markup=MENU)
        elif text in {"Aloqa", "/contact"}:
            async with SessionFactory() as db:
                phone = await contact_phone(db)
            await answer_with_contact(message, "☕ COFFEEUP | ALOQA\n\nSavolingiz bormi? Biz bilan bog‘laning.\n💬 «Operator bilan aloqa» orqali ham yozishingiz mumkin.", phone, reply_markup=MENU)
        elif message.contact:
            require(message.contact.user_id == sender.id, "OWN_CONTACT_REQUIRED", "O‘z telefon raqamingizni yuboring")
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                user.phone = "+" + message.contact.phone_number.lstrip("+")
                user.version += 1
            await message.answer("Telefon saqlandi. Savatdan buyurtmani davom ettiring.", reply_markup=MENU)
        elif message.photo or message.document:
            require(current == "receipt" and bool(data.get("payment_id")), "SELECT_PAYMENT", "Buyurtmalarim bo‘limida chek yuborishni tanlang")
            media = message.photo[-1] if message.photo else message.document
            assert media is not None
            require(media.file_size is not None and media.file_size <= files.MAX_BYTES, "UPLOAD_TOO_LARGE", "Fayl 8 MiB dan katta")
            buf = io.BytesIO()
            await bot.download(media.file_id, destination=buf)
            buf.seek(0)
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await payments.upload(db, user, data["payment_id"], UploadFile(buf, filename="telegram-upload"))
            await state.set_state(None)
            await message.answer("Chek operator tekshiruviga yuborildi. To‘lov hali tasdiqlanmadi.", reply_markup=MENU)
        elif current == "address" and (message.location or text):
            if message.location:
                address = s.AddressIn(latitude=message.location.latitude, longitude=message.location.longitude, label="Telegram GPS")
            else:
                parts = [p.strip() for p in text.split("|", 4)] + [""]*5
                address = s.AddressIn(address=parts[0], landmark=parts[1], entrance=parts[2], apartment=parts[3], instructions=parts[4])
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await customers.execute("addresses", "create", db, user, body=address)
            await state.update_data(address=address.model_dump())
            await payment_choices(message, state)
        elif current == "support" and text:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await customers.execute("support", "create", db, user, body=s.SupportIn(text=text))
                phone = await contact_phone(db)
            await state.set_state(None)
            await answer_with_contact(message, "💬 Murojaat qabul qilindi", phone, reply_markup=MENU)
        elif current == "cancel" and text:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await orders.transition(db, user, data["order_id"], "cancel", s.Action(version=data["order_version"], reason=text))
            await state.set_state(None)
            await message.answer("Buyurtma bekor qilindi", reply_markup=MENU)
        elif current == "review" and text:
            parts = text.split(" ", 1)
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await customers.execute("reviews", "create", db, user, body=s.ReviewIn(order_id=data["order_id"], rating=int(parts[0]), text=parts[1] if len(parts)>1 else ""))
            await state.set_state(None)
            await message.answer("Bahongiz qabul qilindi", reply_markup=MENU)
        elif text in {"Kofe buyurtma qilish", "/menu"}:
            await show_branches(message)
        elif text in {"Mening savatim", "/cart"}:
            await show_cart(message, sender.id, sender.full_name)
        elif text in {"Buyurtmalarim", "/orders"}:
            await show_orders(message, sender.id, sender.full_name)
        elif text in {"Yordam", "Operator bilan aloqa", "/support"}:
            await state.set_state("support")
            async with SessionFactory() as db:
                phone = await contact_phone(db)
            await answer_with_contact(message, "💬 Operator bilan aloqa\n\nSavolingizni yozing", phone)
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
            await message.answer("Sevimli mahsulotlar" if favorites else "Sevimlilar bo‘sh", reply_markup=inline([[(item["name"], "product:"+item["id"])] for item in favorites]))
        elif text in {"Aksiyalar", "/promotions"}:
            async with SessionFactory() as db:
                promos = (await db.scalars(select(m.Promo).where(m.Promo.active.is_(True), m.Promo.expires_at > m.now(), m.Promo.uses < m.Promo.usage_limit).order_by(m.Promo.expires_at).limit(30))).all()
                reply = "\n".join(f"{p.code}: {p.value}{'%' if p.kind == 'PERCENT' else ' UZS'}; minimum {p.minimum_order} UZS" for p in promos)
            await message.answer(reply or "Hozir faol aksiya yo‘q")
        elif text in {"Filiallar", "/branches"}:
            async with SessionFactory() as db:
                branches = (await db.scalars(select(m.Branch).where(m.Branch.active.is_(True)).order_by(m.Branch.name))).all()
                reply = "\n\n".join(f"{b.name}\n{b.address}\n{b.opens_at}–{b.closes_at}\nhttps://www.google.com/maps/search/?api=1&query={b.latitude},{b.longitude}\nhttps://yandex.com/maps/?pt={b.longitude},{b.latitude}&z=16" for b in branches)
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
            await message.answer(reply, reply_markup=inline([[('Reklamani o‘chirish' if subscribed else 'Reklamaga rozilik berish', 'consent:0' if subscribed else 'consent:1')]]))
        else:
            await message.answer("Menyudan tanlang", reply_markup=MENU)
    except (DomainError, ValidationError, IntegrityError, ValueError, KeyError) as exc:
        await message.answer(exc.message if isinstance(exc, DomainError) else "Ma’lumotni tekshiring yoki /start orqali qayta boshlang")


@router.callback_query()
async def on_callback(query: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer()
        return
    await query.answer()
    message, sender = query.message, query.from_user
    raw = query.data or ""
    action, _, value = raw.partition(":")
    try:
        data = await state.get_data()
        if action == "branch":
            async with SessionFactory() as db:
                branch = await get(db, m.Branch, value)
                require(branch.active, "BRANCH_CLOSED", "Filial faol emas")
            await state.update_data(
                branch_id=value,
                product_id=None,
                edit_item=None,
                edit_version=None,
                picked_size=False,
                picked_temp=False,
                picked_flavor=False,
                quantity=1,
            )
            await show_products(message, branch_id=value)
        elif action == "branches":
            await show_branches(message)
        elif action in {"menu", "menupage", "categories", "category", "page"}:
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
                product = await get(db, m.Product, value)
                category = await get(db, m.Category, product.category_id)
                require((product.menu_visible or product.active) and category.active, "UNAVAILABLE", "Mahsulot faol emas")
                branch_id = data.get("branch_id")
                if branch_id:
                    avail = await db.get(m.ProductAvailability, (product.id, branch_id))
                    require(avail is None or avail.available, "PRODUCT_UNAVAILABLE", "Mahsulot ushbu filialda mavjud emas")
                variants = (await db.scalars(select(m.Variant).where(m.Variant.product_id == value).order_by(m.Variant.price, m.Variant.size))).all()
                media_path = catalog.resolve_product_image(product)
                product_id, image_path = product.id, product.image_path
                orderable = product.active and bool(variants)
                if edit is not None:
                    require(orderable, "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
                if not orderable:
                    variant_summary = "\n".join(describe_variants(product, variants))
                    variant_block = f"\n{variant_summary}" if variant_summary else ""
                    if product.price_min is not None and product.price_max is not None:
                        range_text = money(product.price_min) if product.price_min == product.price_max else f"{money(product.price_min).removesuffix(' so‘m')} – {money(product.price_max)}"
                        price_line = f"💰 Narxi: {range_text}\n⏳ Aniq narx hali tasdiqlanmagan. Hozircha buyurtma berib bo‘lmaydi."
                    else:
                        price_line = "💰 Narxi tez orada belgilanadi"
                    title = (
                        f"<b>{product_emoji(product.name)} {escape(product.name)}</b>"
                        f"\n{price_line}{variant_block}"
                        f"\n\n{escape(product.description)}"
                    )
                    rows: list[list[tuple[str, str]]] = [[("Orqaga", "menu"), ("Savat", "cart")]]
                    patch: dict[str, Any] = {
                        "product_id": None,
                        "edit_item": None,
                        "edit_version": None,
                        "picked_size": False,
                        "picked_temp": False,
                        "picked_flavor": False,
                        "quantity": 1,
                    }
                else:
                    sizes = {"S": "Kichik", "M": "O‘rtacha", "L": "Katta", "U": "Bir porsiya"}
                    temps = ordered_temperatures(product.temperatures)
                    patch = {
                        "product_id": value,
                        "size": edit.size if edit else variants[0].size,
                        "temperature": edit.temperature if edit else temps[0],
                        "flavor": edit.flavor if edit else product.flavors[0],
                        "sugar": edit.sugar if edit else product.sugar_levels[0],
                        "option_ids": list(edit.option_ids) if edit else [],
                        "edit_item": edit.id if edit else None,
                        "edit_version": edit.version if edit else None,
                        "quantity": edit.quantity if edit else 1,
                        "picked_size": len(variants) <= 1,
                        "picked_temp": len(temps) <= 1,
                        "picked_flavor": len(product.flavors) <= 1,
                    }
                    step = next_variant_step(product, variants, patch)
                    favorite = await db.get(m.Favorite, (user.id, product.id))
                    if step is None:
                        title, rows = quantity_controls(product, variants, patch)
                        rows.insert(-1, [("Sevimlilardan olish" if favorite else "Sevimlilarga qo‘shish", "fav:" + product.id)])
                    else:
                        prompt, rows = step
                        price_summary = ", ".join(f"{sizes.get(v.size, v.size)}: {money(v.price)}" for v in variants)
                        variant_summary = "\n".join(describe_variants(product, variants))
                        variant_block = f"\n{variant_summary}" if variant_summary else ""
                        title = (
                            f"<b>{product_emoji(product.name)} {escape(product.name)}</b>"
                            f"\n💰 {escape(price_summary)}{variant_block}"
                            f"\n\n{escape(product.description)}\n\n{prompt}"
                        )
                        rows.append([("Sevimlilardan olish" if favorite else "Sevimlilarga qo‘shish", "fav:" + product.id)])
                        rows.append([("Orqaga", "menu"), ("Savat", "cart")])
            await state.update_data(**patch)
            await send_product_card(message, title, inline(rows), media_path, product_id=product_id, image_path=image_path)
        elif action == "fav":
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                exists = await db.get(m.Favorite, (user.id, value))
                await customers.execute("favorites", "remove" if exists else "add", db, user, id=value)
            await message.answer("Sevimlilar yangilandi")
        elif action in {"size", "temp", "flavor", "pickqty", "sugar", "option", "add"}:
            require(bool(data.get("product_id")), "SELECTION_EXPIRED", "Mahsulotni qayta tanlang")
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                product = await get(db, m.Product, data["product_id"])
                category = await get(db, m.Category, product.category_id)
                require(product.active and category.active, "UNAVAILABLE", "Mahsulot faol emas")
                variants = (await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id).order_by(m.Variant.price, m.Variant.size))).all()
                require(bool(variants), "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
                updated_data = dict(data)
                if action == "size":
                    require(any(v.size == value for v in variants), "INVALID_SIZE", "Hajm mavjud emas")
                    updated_data["size"] = value
                    updated_data["picked_size"] = True
                    await state.update_data(size=value, picked_size=True)
                elif action == "temp":
                    require(value in product.temperatures, "INVALID_TEMPERATURE", "Harorat mavjud emas")
                    updated_data["temperature"] = value
                    updated_data["picked_temp"] = True
                    await state.update_data(temperature=value, picked_temp=True)
                elif action == "flavor":
                    index = int(value)
                    require(0 <= index < len(product.flavors), "INVALID_FLAVOR", "Ta’m mavjud emas")
                    chosen_flavor = product.flavors[index]
                    updated_data["flavor"] = chosen_flavor
                    updated_data["picked_flavor"] = True
                    await state.update_data(flavor=chosen_flavor, picked_flavor=True)
                elif action == "pickqty":
                    qty_delta = int(value)
                    if qty_delta == 0:
                        return
                    qty = max(1, min(99, int(updated_data.get("quantity", 1)) + qty_delta))
                    updated_data["quantity"] = qty
                    await state.update_data(quantity=qty)
                elif action in {"sugar", "option"}:
                    selected = list(updated_data.get("option_ids", []))
                    if action == "sugar":
                        sugar_val = int(value)
                        require(sugar_val in product.sugar_levels, "INVALID_COMBINATION", "Tanlov noto‘g‘ri")
                        updated_data["sugar"] = sugar_val
                        await state.update_data(sugar=sugar_val)
                    elif value in selected:
                        selected.remove(value)
                        updated_data["option_ids"] = selected
                        await state.update_data(option_ids=selected)
                    else:
                        selected.append(value)
                        updated_data["option_ids"] = selected
                        await state.update_data(option_ids=selected)

                if action == "add":
                    item_data = {
                        "product_id": updated_data["product_id"],
                        "size": updated_data.get("size") or variants[0].size,
                        "temperature": updated_data.get("temperature") or ordered_temperatures(product.temperatures)[0],
                        "flavor": updated_data.get("flavor") or product.flavors[0],
                        "sugar": updated_data.get("sugar", product.sugar_levels[0]),
                        "option_ids": list(updated_data.get("option_ids", [])),
                        "quantity": max(1, min(99, int(updated_data.get("quantity", 1)))),
                    }
                    if updated_data.get("edit_item"):
                        await customers.execute("cart", "update", db, user, id=updated_data["edit_item"], body=s.CartItemPatch(**item_data, version=updated_data["edit_version"]))
                    else:
                        await customers.execute("cart", "add", db, user, body=s.CartItemIn(**item_data))
                    rows, text = [[("Savat", "cart"), ("Yana kofe tanlash", "menu")]], "✅ Ajoyib! Ichimlik savatingizga qo‘shildi.\n\nDavom etamizmi yoki buyurtmani rasmiylashtiramizmi?"
                elif action == "pickqty":
                    text, rows = quantity_controls(product, variants, updated_data)
                else:
                    step = next_variant_step(product, variants, updated_data)
                    if step is not None:
                        text, rows = step
                        rows.append([("Orqaga", "menu"), ("Savat", "cart")])
                    else:
                        text, rows = quantity_controls(product, variants, updated_data)
            if action == "add":
                await state.update_data(product_id=None, edit_item=None, edit_version=None, picked_size=False, picked_temp=False, picked_flavor=False, quantity=1)
                await message.answer(text, reply_markup=inline(rows))
            elif action == "pickqty":
                await edit_or_answer_card(message, text, inline(rows))
            else:
                await message.answer(text, parse_mode="HTML", reply_markup=inline(rows))
        elif action in {"cart", "qty", "remove", "repeat"}:
            if action != "cart":
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    if action == "repeat":
                        await customers.repeat(db, user, value)
                    else:
                        identity, _, delta = value.partition(":")
                        item = await get(db, m.CartItem, identity)
                        if action == "remove":
                            await customers.execute("cart", "remove", db, user, id=identity, body=s.Version(version=item.version))
                        else:
                            payload = s.CartItemIn.model_validate(item).model_dump()
                            payload["quantity"] += int(delta)
                            await customers.execute("cart", "update", db, user, id=identity, body=s.CartItemPatch(**payload, version=item.version))
            await show_cart(message, sender.id, sender.full_name)
        elif action == "checkout":
            require(bool(data.get("branch_id")), "BRANCH_REQUIRED", "Avval kofe buyurtma qilish bo‘limida filialni tanlang")
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                phone = user.phone
            if not phone:
                await message.answer("📱 Buyurtma uchun telefon raqamingiz kerak.\nQuyidagi tugma orqali o‘z raqamingizni yuboring 👇", reply_markup=CONTACT)
            else:
                await message.answer("🛍 Buyurtmani qanday olasiz?", reply_markup=inline([[('Olib ketish', 'fulfill:PICKUP'), ('Yetkazib berish', 'fulfill:DELIVERY')]]))
        elif action == "fulfill":
            require(value in {"PICKUP", "DELIVERY"}, "INVALID_FULFILLMENT", "Tanlov noto‘g‘ri")
            await state.update_data(fulfillment=value, address=None)
            if value == "PICKUP":
                await payment_choices(message, state)
            else:
                await state.set_state("address")
                async with SessionFactory.begin() as db:
                    user = await customer(db, sender.id, sender.full_name)
                    saved = (await db.scalars(select(m.Address).where(m.Address.user_id == user.id).order_by(m.Address.created_at.desc()).limit(10))).all()
                if saved:
                    await message.answer("Saqlangan manzillar", reply_markup=inline([[(a.label+": "+a.address[:50], "saved:"+a.id)] for a in saved]))
                await message.answer("📍 Qayerga yetkazib beramiz?\n\nJoylashuvingizni yuboring yoki manzilni yozing:\nManzil | mo‘ljal | kirish | xonadon | ko‘rsatma", reply_markup=LOCATION)
        elif action == "saved":
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                address = await get(db, m.Address, value)
                require(address.user_id == user.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
                payload = s.AddressIn.model_validate(address).model_dump()
            await state.update_data(address=payload)
            await payment_choices(message, state)
        elif action == "pay":
            await state.update_data(payment_method=value, expected_total=None)
            data = await state.get_data()
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                await orders.finance_lock(db)
                body = await checkout_body(db, user, data)
                quote = await orders.price(db, user, body)
            # Freeze the exact confirmed payload, not a mutable cart reference.
            await state.update_data(expected_total=quote.total, checkout_payload={**body.model_dump(mode="json"), "expected_total": quote.total}, checkout_key=secrets.token_urlsafe(24))
            await message.answer(f"🛒 <b>BUYURTMANGIZ</b>\n\n☕ Mahsulotlar: {money(quote.subtotal)}\n📦 Buyurtma ustamasi: {money(quote.order_surcharge)}\n🚚 Yetkazib berish: BEPUL\n🏷 Chegirma: {money(quote.discount)}\n🎁 Bonus: {money(quote.bonus_spent)}\n\n💰 <b>Jami: {money(quote.total)}</b>", parse_mode="HTML", reply_markup=inline([[('Buyurtmani tasdiqlash', 'confirm')]]))
        elif action == "confirm":
            require(bool(data.get("checkout_payload")), "QUOTE_EXPIRED", "Hisobni qayta oling")
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                order = await orders.checkout(db, user, s.Checkout(**data["checkout_payload"]), data["checkout_key"])
                number, oid = order.number, order.id
                payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == oid))
                assert payment is not None
                pid, transfer = payment.id, payment.method != "CASH"
                phone = await contact_phone(db)
            await answer_with_contact(message, "✅ Buyurtma qabul qilindi: "+number, phone, reply_markup=inline([[('To‘lov va chek', 'receipt:'+pid)]] if transfer else [[('Buyurtmalarim', 'orderpage:0')]]))
        elif action == "receipt":
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                payment = await get(db, m.Payment, value)
                await payments.access(db, user, payment)
                require(payment.method != "CASH" and payment.status in {"UNPAID", "REJECTED"}, "INVALID_PAYMENT_STATE", "Chek talab qilinmaydi")
                destination = payment.destination_snapshot
                text = f"Aniq summa: {payment.amount} UZS\nQabul qiluvchi: {destination.get('recipient', '')}\nKarta: {destination.get('card_number', '')}\nMustaqil to‘lang, keyin haqiqiy JPEG/PNG yoki PDF chekni yuboring (8 MiB gacha). Operator kelgan mablag‘ni tekshiradi."
                qr = destination.get("qr_path")
                phone = await contact_phone(db)
            await state.update_data(payment_id=value)
            await state.set_state("receipt")
            await answer_with_contact(message, text, phone)
            if qr:
                qr_file = files.try_resolve(qr)
                if qr_file is None:
                    LOG.warning("Payment QR file unavailable payment_id=%s qr_path=%r storage_path=%s", value, qr, settings().storage_path)
                else:
                    try:
                        await message.answer_document(FSInputFile(qr_file), caption="QR faylini saqlab, bank ilovasida ochishingiz mumkin")
                    except (TelegramAPIError, OSError) as exc:
                        LOG.warning("Telegram QR send failed payment_id=%s qr_path=%r error_type=%s error=%s", value, qr, type(exc).__name__, exc)
        elif action in {"cancel", "review"}:
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                order = await get(db, m.Order, value)
                await orders.access(db, user, order)
                version = order.version
            await state.update_data(order_id=value, order_version=version)
            await state.set_state(action)
            await message.answer("Bekor qilish sababini yozing" if action == "cancel" else "1–5 baho va izoh yozing. Masalan: 5 Juda yaxshi")
        elif action == "orderpage":
            await show_orders(message, sender.id, sender.full_name, max(0, int(value)))
        elif action == "consent":
            async with SessionFactory.begin() as db:
                user = await customer(db, sender.id, sender.full_name)
                user.marketing_consent = value == "1"
                user.version += 1
            await message.answer("Reklama roziligi yangilandi")
    except (DomainError, ValidationError, IntegrityError, ValueError, KeyError) as exc:
        LOG.warning("Bot callback failed action=%s value=%s error_type=%s detail=%s", action, value, type(exc).__name__, exc)
        await message.answer(exc.message if isinstance(exc, DomainError) else "Tanlovni qayta tekshiring yoki /start orqali boshlang")
