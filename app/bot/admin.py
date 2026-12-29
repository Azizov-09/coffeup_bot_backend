"""Private administrator UI over the existing catalog, orders, payments and reporting services."""
import io
from datetime import datetime, timedelta
from html import escape
from typing import Literal, cast
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageOriginUser,
)
from fastapi import UploadFile
from sqlalchemy import func, select

from app.bot.ui import html_pages, money, product_emoji, send_product_preview, send_styled
from app.core.business import (
    SIZE_ORDER,
    is_coffee_product,
    is_hot_dog_product,
    ordered_temperatures,
    product_flavor_label,
    product_flavors,
    product_size_emoji,
    size_label,
    sugar_label,
    temp_label,
)
from app.core.config import settings
from app.core.errors import DomainError, require
from app.db import models as m
from app.db.session import SessionFactory
from app.modules import admin, catalog, common, files, orders, payments, reports, telegram_admin
from app.modules import schemas as s
from app.modules.common import audit, get

router = Router(name="administrator")
TZ = ZoneInfo("Asia/Tashkent")
STATUSES = {"NEW": "🔔 Yangi", "ACCEPTED": "✅ Qabul qilindi", "PREPARING": "👨‍🍳 Tayyorlanmoqda", "READY": "🟢 Tayyor", "DELIVERING": "🚚 Yetkazilmoqda", "COMPLETED": "✅ Yakunlandi", "CANCELLED": "❌ Bekor qilindi"}
HOME = [[("🏠 Bosh menyu", "home")]]
PRESET_FLAVORS = ("Klassik", "Karamel", "Vanil", "Amerikana")


def keyboard(rows):
    buttons = []
    for row in rows:
        cells = []
        for label, value in row:
            style = None
            if value.startswith(("cancel", "reject", "unlink", "dv:", "admindetach:")) or (value.startswith("toggle:") and label.startswith(("❌", "O‘chirish"))):
                style = "danger"
            elif value.startswith(("accept", "complete", "approve", "confirm-cash", "yes", "stats:", "addadmin")) or (value.startswith("pref:") and label.startswith("🟢")) or (value.startswith("toggle:") and label.startswith(("✅", "Faollashtirish"))):
                style = "success"
            elif value.startswith(("https://", "list:NEW:", "payments:", "receipt:", "payment:", "location:", "tt:", "tf:", "flavors:", "ef:", "admins:", "adminview:", "admininvite:")):
                style = "primary"
            data = {"text": label, "url" if value.startswith("https://") else "callback_data": value if value.startswith("https://") else "a:"+value}
            if style and "style" in InlineKeyboardButton.model_fields:
                data["style"] = style
            cells.append(InlineKeyboardButton(**data))
        buttons.append(cells)
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def display(message: Message, text: str, rows, edit=False):
    markup = keyboard(rows)
    pages = html_pages(text)
    if len(pages) > 1:
        edit = False
    for page in pages[:-1]:
        await message.answer(page, parse_mode="HTML")
    text = pages[-1]
    if edit and message.text:
        try:
            await send_styled(message.edit_text, text, parse_mode="HTML", reply_markup=markup)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            if "can't be edited" not in str(exc).lower() and "not found" not in str(exc).lower():
                raise
    await send_styled(message.answer, text, parse_mode="HTML", reply_markup=markup)


async def dashboard(db, actor):
    today = datetime.now(TZ).date()
    summary = await reports.execute("summary", db, actor, date_from=today, date_to=today)
    new = await db.scalar(select(func.count()).select_from(m.Order).where(m.Order.status == "NEW"))
    pending = await db.scalar(select(func.count()).select_from(m.Payment).where(m.Payment.status == "PENDING_VERIFICATION"))
    completed = await db.scalar(reports.date_filters(select(func.count()).select_from(m.Order).where(m.Order.status == "COMPLETED"), m.Order, today, today))
    text = f"<b>☕ COFFEEUP | ADMIN</b>\n\nAssalomu alaykum, {escape(actor.name)}!\n\n<b>📊 Bugungi ko‘rsatkichlar</b>\n💰 Tushum: <b>{money(summary['collected_revenue'])}</b>\n📦 Buyurtmalar: {summary['orders']} ta\n🔔 Yangi: {new} ta\n🧾 Tekshirilmagan to‘lovlar: {pending} ta\n✅ Yakunlangan: {completed} ta"
    rows = [[(f"🔔 Yangi buyurtmalar ({new})", "list:NEW:0")], [("📦 Faol buyurtmalar", "list:ACTIVE:0"), (f"🧾 To‘lovlar ({pending})", "payments:0")], [("☕ Mahsulotlar", "products:0"), ("👥 Mijozlar", "customers:0")], [("📊 Statistika", "stats:today"), ("✅ Yakunlangan", "list:COMPLETED:0")], [("💬 Murojaatlar", "support:0"), ("⚙️ Sozlamalar", "settings")], [("📢 Xabarnomalar", "notifications")], [("👑 Adminlar", "admins:0"), ("🔐 Admin ulash", "linkadmin")], [("🔄 Yangilash", "home")]]
    url = settings().public_frontend_url
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
        rows.insert(-1, [("🌐 Web boshqaruv paneli", url)])
    return text, rows


async def order_card(db, actor, identity, *, new_order=False):
    order = await get(db, m.Order, identity)
    await orders.access(db, actor, order)
    customer = await get(db, m.User, order.customer_id)
    branch = await get(db, m.Branch, order.branch_id)
    payment = await db.scalar(select(m.Payment).where(m.Payment.order_id == order.id))
    items = (await db.scalars(select(m.OrderItem).where(m.OrderItem.order_id == order.id).order_by(m.OrderItem.id))).all()
    heading = "🔔 YANGI BUYURTMA " if new_order else "📦 "
    lines = [f"<b>{heading}{escape(order.number)}</b> · {STATUSES[order.status]}", order.created_at.astimezone(TZ).strftime("%d.%m.%Y %H:%M"), f"\n👤 {escape(customer.name)} · {escape(customer.phone or 'Telefon yo‘q')}", f"🏪 {escape(branch.name)}", "\n<b>🛍 Buyurtma tarkibi</b>"]
    for item in items:
        snap = item.snapshot
        is_hot_dog = is_hot_dog_product(snap.get("name", ""))
        opts_list = snap.get("options", [])
        options = ", ".join(
            f"{escape(o['name'])} (+{money(int(o['price_delta']))})" if o.get("price_delta") else escape(o["name"])
            for o in opts_list
        ) or "Yo‘q"
        size_text = size_label(str(snap.get("size", "")))
        temp_text = temp_label(str(snap.get("temperature", "")))
        sugar_text = sugar_label(int(snap.get("sugar", 0)))
        lines.append(
            f"{product_emoji(snap['name'])} <b>{escape(snap['name'])}</b> × {item.quantity}\n"
            f"🌡 Harorat: {escape(temp_text)} · "
            f"{'🥖 Non turi' if is_hot_dog else '🍯 Ta’m'}: {escape(snap.get('flavor', 'Klassik'))}\n"
            f"{product_size_emoji(snap.get('name', ''))} Hajm: {escape(size_text)} · 🍬 Shakar: {escape(sugar_text)}\n"
            f"➕ Qo‘shimchalar: {options}\n"
            f"💵 {money(item.unit_price)} × {item.quantity} = <b>{money(item.unit_price * item.quantity)}</b>"
        )
    address = order.address_snapshot or {}
    addr_parts = [p for p in (
        address.get("address", ""),
        f"Mo‘ljal: {address['landmark']}" if address.get("landmark") else "",
        f"Kirish: {address['entrance']}" if address.get("entrance") else "",
        f"Xonadon: {address['apartment']}" if address.get("apartment") else "",
        f"Ko‘rsatma: {address['instructions']}" if address.get("instructions") else "",
    ) if p]
    gps_line = (
        f"📍 GPS: {address['latitude']:.5f}, {address['longitude']:.5f}"
        if address.get("latitude") is not None and address.get("longitude") is not None
        else ""
    )
    lines.extend([
        f"\n🚚 {'Yetkazib berish' if order.fulfillment == 'DELIVERY' else 'Olib ketish'}",
        *(escape(part) for part in addr_parts),
        *([gps_line] if gps_line else []),
        f"Izoh: {escape(order.notes)}" if order.notes else "Izoh: —",
        f"\nMahsulotlar: {money(order.subtotal)}",
        f"📦 Buyurtma ustamasi: {money(order.order_surcharge)}",
        f"🚚 Yetkazish: {'BEPUL' if order.delivery_fee == 0 else money(order.delivery_fee)}",
        f"Chegirma: {money(order.discount)} · Bonus: {money(order.bonus_spent)}",
        f"<b>💰 Jami: {money(order.total)}</b>",
    ])
    rows = []
    if payment:
        lines.append(f"💳 {escape(payment.method)} · {escape(payment.status)}")
        rows.append([("🧾 To‘lov va chek", "payment:"+payment.id)])
        receipt = await db.scalar(select(m.Receipt).where(m.Receipt.payment_id == payment.id).order_by(m.Receipt.created_at.desc()).limit(1))
        if receipt:
            rows.append([("🧾 Chekni ko‘rish", "receipt:"+receipt.id)])
        if (
            receipt
            and receipt.status == "PENDING_VERIFICATION"
            and payment.status == "PENDING_VERIFICATION"
            and order.status not in {"CANCELLED", "COMPLETED"}
        ):
            rows.append(
                [
                    ("🟢 To‘landi", f"approve:{payment.id}:{payment.version}"),
                    ("🔴 To‘lanmadi", f"reject:{payment.id}:{payment.version}"),
                ]
            )
    actions = {"ACCEPTED": ("Qabul qilish", "accept"), "PREPARING": ("Tayyorlash", "start-preparation"), "READY": ("Tayyor", "mark-ready"), "DELIVERING": ("Yetkazish", "dispatch"), "COMPLETED": ("Yakunlash", "complete"), "CANCELLED": ("Bekor qilish", "cancel")}
    for target in sorted(orders.TRANSITIONS[order.status]):
        if target == "PREPARING" and payment and payment.method != "CASH" and payment.status != "PAID":
            continue
        if target == "DELIVERING" and order.fulfillment != "DELIVERY":
            continue
        if target == "COMPLETED" and (not payment or payment.status != "PAID" or order.status != ("DELIVERING" if order.fulfillment == "DELIVERY" else "READY")):
            continue
        if target == "CANCELLED" and payment and payment.status == "PAID":
            continue
        label, action = actions[target]
        rows.append([(label, f"{action}:{order.id}:{order.version}")])
    if address.get("latitude") is not None and address.get("longitude") is not None:
        rows.append([("📍 GPS lokatsiya", "location:"+order.id), ("🗺 Xaritani ochish", f"https://www.google.com/maps/search/?api=1&query={address['latitude']},{address['longitude']}")])
    if customer.phone:
        rows.append([("📞 Mijoz bilan bog‘lanish", "contact:"+customer.id)])
    rows += HOME
    return "\n".join(lines), rows


async def payment_card(db, actor, identity):
    payment = await get(db, m.Payment, identity)
    order = await payments.access(db, actor, payment)
    receipt = await db.scalar(select(m.Receipt).where(m.Receipt.payment_id == payment.id).order_by(m.Receipt.created_at.desc()).limit(1))
    customer = await get(db, m.User, order.customer_id)
    text = f"<b>🧾 TO‘LOVNI TEKSHIRISH</b>\n\n📦 {escape(order.number)}\n👤 {escape(customer.name)}\n💳 {payment.method} · {payment.status}\n💰 Kutilayotgan summa: <b>{money(payment.amount)}</b>\n\nPul haqiqatan hisobga kelganini tekshiring."
    rows = []
    if receipt:
        text += f"\nChek vaqti: {receipt.created_at.astimezone(TZ):%d.%m.%Y %H:%M}"
        ocr = receipt.ocr
        if ocr.get("status") == "EXTRACTED":
            amount = ocr.get("amount")
            text += f"\nChekdagi summa: {money(amount) if isinstance(amount, int) else 'Aniqlanmadi'}\nIshonchlilik: {escape(str(ocr.get('confidence', '—')))}%"
            if ocr.get("date"):
                text += "\nChek sanasi: " + escape(str(ocr["date"]))
        else:
            text += "\nChekni avtomatik o‘qish mavjud emas; qo‘lda tekshiring."
        warnings = {"AMOUNT_MISMATCH": "⚠️ Chekdagi summa buyurtmaga mos emas", "DUPLICATE_REFERENCE": "⚠️ Chek raqami avval ishlatilgan", "LOW_CONFIDENCE": "⚠️ Chek matni ishonchli o‘qilmadi", "AMOUNT_NOT_FOUND": "⚠️ Chekdagi summa aniqlanmadi", "FRACTIONAL_AMOUNT": "⚠️ Chekdagi summa kasr qismini tekshiring"}
        for warning in ocr.get("warnings", []):
            text += "\n" + warnings.get(warning, "⚠️ " + escape(str(warning)))
        rows.append([("🧾 Chekni ochish", "receipt:"+receipt.id)])
    if (
        receipt
        and receipt.status == "PENDING_VERIFICATION"
        and payment.status == "PENDING_VERIFICATION"
        and order.status not in {"CANCELLED", "COMPLETED"}
    ):
        rows.append([("🟢 To‘landi", f"approve:{payment.id}:{payment.version}"), ("🔴 To‘lanmadi", f"reject:{payment.id}:{payment.version}")])
    if payment.method == "CASH" and payment.status == "UNPAID" and order.status not in {"CANCELLED", "COMPLETED"}:
        rows.append([("✅ Naqd olindi", f"confirm-cash:{payment.id}:{payment.version}")])
    rows += [[("📦 Buyurtma", "order:"+order.id)]] + HOME
    return text, rows


class AdminMessage(Filter):
    async def __call__(self, message: Message):
        if not message.from_user:
            return False
        text = message.text or ""
        if text.startswith(("/admin", "/start admin_")):
            return True
        async with SessionFactory() as db:
            return bool(await db.scalar(select(m.User.id).where(m.User.telegram_id == message.from_user.id, m.User.role == "ADMIN")))


@router.message(AdminMessage())
async def on_message(message: Message, state: FSMContext, bot):
    if not message.from_user or message.chat.type != "private" or message.chat.id != message.from_user.id:
        return
    try:
        result: tuple[str, list]
        text = (message.text or "").strip()
        invite_bot_username = None
        if await state.get_state() == "admin_add_link" and not text.startswith(("/start", "/admin", "/cancel")):
            invite_bot_username = (await bot.get_me()).username
            require(bool(invite_bot_username), "BOT_USERNAME_MISSING", "Bot username aniqlanmadi")
        async with SessionFactory.begin() as db:
            username = getattr(message.from_user, "username", None)
            if text.startswith("/start admin_"):
                actor = await telegram_admin.redeem(db, text.split("admin_", 1)[1], message.from_user.id, username)
                await state.clear()
            else:
                actor = await telegram_admin.principal(db, message.from_user.id, username)
            data = await state.get_data()
            current = await state.get_state()
            if text.startswith(("/start", "/admin", "/cancel")):
                await state.clear()
                result = await dashboard(db, actor)
            elif current == "admin_reason":
                require(1 <= len(text) <= 1000, "REASON_REQUIRED", "Sababni yozing (1–1000 belgi)")
                await state.update_data(reason=text)
                result = (f"<b>Amalni tasdiqlaysizmi?</b>\nSabab: {escape(text)}", [[("✅ Tasdiqlash", "yes"), ("⬅️ Bekor qilish", "home")]])
                await state.set_state("admin_confirm")
            elif current == "admin_price":
                require(text.isdecimal() and 0 < int(text) <= 1_000_000_000, "INVALID_PRICE", "Butun so‘mda narx yozing")
                await state.update_data(new_price=int(text))
                await state.set_state("admin_confirm")
                result = (f"Narxni {money(int(text))} qilishni tasdiqlang", [[("✅ Tasdiqlash", "yes")]]+HOME)
            elif current == "admin_flavors":
                raw_flavors = [part.strip() for part in text.split(",") if part.strip()]
                unique_flavors = list(dict.fromkeys(raw_flavors))
                product = await get(db, m.Product, data["product_id"])
                flavor_label = product_flavor_label(product, plural=True)
                require(1 <= len(unique_flavors) <= 20 and all(len(item) <= 80 for item in unique_flavors), "INVALID_FLAVORS", f"1–20 ta {flavor_label.lower()} nomini vergul bilan yozing")
                payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
                body = s.ProductPatch(
                    **{k: payload[k] for k in s.ProductIn.model_fields if k != "flavors"},
                    flavors=unique_flavors,
                    version=data["version"],
                )
                await catalog.execute("products", "update", db, actor, id=product.id, body=body)
                await state.clear()
                result = ("✅ Mahsulot ta’mlari yangilandi", [[("☕ Mahsulotga qaytish", "product:" + product.id)]] + HOME)
            elif current == "admin_search":
                await state.set_state(None)
                await state.update_data(customer_search=text[:120])
                result = await customer_list(db, actor, 0, text[:120])
            elif current == "admin_link_search":
                search = text.strip().lstrip("@").strip()
                require(1 <= len(search) <= 120, "INVALID_SEARCH", "Admin ismi yoki loginini yozing")
                await state.clear()
                pattern = "%"+search+"%"
                candidates = (await db.scalars(
                    select(m.User).where(
                        m.User.role == "ADMIN",
                        m.User.active.is_(True),
                        m.User.telegram_id.is_(None),
                        m.User.login.is_not(None),
                        (m.User.name.ilike(pattern) | m.User.login.ilike(pattern)),
                    ).order_by(m.User.name, m.User.login).limit(8)
                )).all()
                rows = [[(f"{candidate.name} · @{candidate.login}", f"admininvite:{candidate.id}")] for candidate in candidates]
                result = (
                    "<b>🔐 Telegramga ulash uchun adminni tanlang</b>"
                    + ("\nFaol, ulanmagan admin topilmadi. Avval web panelda ADMIN akkauntini yarating." if not candidates else ""),
                    rows + HOME,
                )
            elif current == "admin_add_id":
                extracted = _extract_telegram_target(message)
                if extracted is not None:
                    tg_id, candidate_name, candidate_username = extracted
                    added = await telegram_admin.grant_by_telegram_id(
                        db, actor, tg_id, name=candidate_name, username=candidate_username
                    )
                    await state.clear()
                    result = _admin_detail_card(
                        added, actor, notice="✅ Yangi admin qo‘shildi! Endi /admin orqali kirishi mumkin."
                    )
                else:
                    parsed = _parse_telegram_id_input(text)
                    username_input = _parse_telegram_username_input(text) if parsed is None else None
                    if parsed is not None:
                        tg_id, custom_name = parsed
                        added = await telegram_admin.grant_by_telegram_id(db, actor, tg_id, name=custom_name)
                        await state.clear()
                        result = _admin_detail_card(
                            added, actor, notice="✅ Yangi admin qo‘shildi! Endi /admin orqali kirishi mumkin."
                        )
                    elif username_input is not None:
                        username, custom_name = username_input
                        added = await telegram_admin.grant_by_telegram_username(
                            db, actor, username, name=custom_name
                        )
                        await state.clear()
                        result = _admin_detail_card(
                            added,
                            actor,
                            notice="✅ Telegram username orqali admin qo‘shildi! Endi /admin orqali kirishi mumkin.",
                        )
                    else:
                        result = (
                            "⚠️ <b>Telegram ID yoki @username kiriting</b> (username orqali topish uchun u odam botga avval /start yuborgan bo‘lishi kerak).\n\n"
                            "Quyidagilardan birini yuboring:\n"
                            "• Raqamli Telegram ID: <code>123456789</code>\n"
                            "• ID va ism: <code>123456789 Ali</code>\n"
                            "• Username: <code>@ali_user</code> (ixtiyoriy ism bilan: <code>@ali_user Ali</code>)\n"
                            "• Yoki odamning <b>kontaktini</b> / biror <b>xabarini forward</b> qiling.\n\n"
                            "Agar ID ni bilmasangiz, <b>🔗 Tezkor taklif havolasi</b> yaratib yuboring.",
                            [[("🔗 Tezkor taklif havolasi", "addadmin_link")], [("👑 Adminlar", "admins:0")]] + HOME,
                        )
            elif current == "admin_add_link":
                require(1 <= len(text) <= 120, "INVALID_NAME", "Admin ismini kiriting (1–120 belgi)")
                assert invite_bot_username is not None
                target, token = await telegram_admin.create_invite(db, actor, text)
                invite = f"https://t.me/{invite_bot_username}?start=admin_{token}"
                await state.clear()
                result = (
                    f"<b>🔗 {escape(target.name)} uchun bir martalik admin havolasi</b>\n\n"
                    "Shu havolani yangi adminning o‘ziga yuboring — u bosishi bilan Telegram ID si avtomatik bog‘lanadi.\n"
                    "⏳ Havola 20 daqiqa amal qiladi.\n\n"
                    f"{invite}",
                    [[("👑 Adminlar", "admins:0")]] + HOME,
                )
            elif current == "admin_reply":
                require(0 < len(text) <= 4000, "INVALID_TEXT", "Javobni yozing")
                support = await get(db, m.Support, data["support_id"])
                await admin.execute("support", "reply", db, actor, id=support.id, body=s.Reply(version=data["version"], text=text))
                await state.clear()
                result = ("✅ Javob saqlandi", HOME)
            elif current == "admin_photo" and (message.photo or message.document):
                media = message.photo[-1] if message.photo else message.document
                require(media is not None and media.file_size is not None and media.file_size <= files.MAX_BYTES, "UPLOAD_TOO_LARGE", "Rasm 8 MiB dan oshmasin")
                assert media is not None
                buffer = io.BytesIO()
                await bot.download(media.file_id, destination=buffer)
                buffer.seek(0)
                await catalog.execute("products", "image", db, actor, id=data["product_id"], file=UploadFile(buffer, filename="product-image"), version=data["version"])
                await state.clear()
                result = ("✅ Mahsulot rasmi yangilandi", HOME)
            else:
                result = await dashboard(db, actor)
        await display(message, *result)
    except DomainError as exc:
        await message.answer(escape(exc.message), parse_mode="HTML")


async def customer_list(db, actor, page, search=""):
    stmt = select(m.User).where(m.User.role == "CUSTOMER")
    if search:
        stmt = stmt.where(m.User.name.ilike("%"+search+"%") | m.User.phone.ilike("%"+search+"%"))
    entities = (await db.scalars(stmt.order_by(m.User.created_at.desc(), m.User.id).offset(page*8).limit(9))).all()
    rows = [[(p.name[:60], "customer:"+p.id)] for p in entities[:8]]
    prefix = "searchpage" if search else "customers"
    if page:
        rows.append([("⬅️ Oldingi", f"{prefix}:{page-1}")])
    if len(entities) > 8:
        rows.append([("➡️ Keyingi", f"{prefix}:{page+1}")])
    rows += [[("🔎 Qidirish", "search")]]+HOME
    return "<b>👥 Mijozlar</b>"+("\nMijoz topilmadi" if not entities else ""), rows


def _extract_telegram_target(message: Message) -> tuple[int, str, str | None] | None:
    contact = getattr(message, "contact", None)
    if contact is not None:
        user_id = getattr(contact, "user_id", None)
        if isinstance(user_id, int):
            first = getattr(contact, "first_name", "") or ""
            last = getattr(contact, "last_name", "") or ""
            full_name = " ".join(part for part in (str(first).strip(), str(last).strip()) if part)
            return user_id, full_name, None
        if isinstance(getattr(contact, "phone_number", None), str):
            require(False, "CONTACT_ID_MISSING", "Bu kontakt Telegram akkauntiga ulanmagan. Raqamli Telegram ID yozing.")
    origin = getattr(message, "forward_origin", None)
    if isinstance(origin, MessageOriginUser):
        sender = origin.sender_user
        require(not sender.is_bot, "INVALID_TELEGRAM_ID", "Bot hisobini admin qilib bo‘lmaydi")
        return sender.id, sender.full_name, sender.username
    origin_type = getattr(origin, "type", None)
    if isinstance(origin_type, str) and origin_type in {"hidden_user", "chat", "channel"}:
        require(
            False,
            "FORWARD_PRIVACY_HIDDEN",
            "Foydalanuvchi maxfiylik sozlamasi tufayli ID yashirilgan. Raqamli Telegram ID yozing yoki taklif havolasidan foydalaning.",
        )
    fwd = getattr(message, "forward_from", None)
    fwd_id = getattr(fwd, "id", None)
    if isinstance(fwd_id, int):
        require(not getattr(fwd, "is_bot", False), "INVALID_TELEGRAM_ID", "Bot hisobini admin qilib bo‘lmaydi")
        fwd_name = str(getattr(fwd, "full_name", "") or "")
        fwd_user = getattr(fwd, "username", None)
        return fwd_id, fwd_name, fwd_user if isinstance(fwd_user, str) else None
    return None


def _parse_telegram_id_input(text: str) -> tuple[int, str] | None:
    cleaned = text.strip()
    if not cleaned:
        return None
    if "|" in cleaned:
        id_raw, name_raw = cleaned.split("|", 1)
    else:
        parts = cleaned.split(None, 1)
        id_raw = parts[0]
        name_raw = parts[1] if len(parts) > 1 else ""
    id_part = id_raw.strip()
    if not id_part.isdecimal() or int(id_part) <= 0:
        return None
    return int(id_part), name_raw.strip()


def _parse_telegram_username_input(text: str) -> tuple[str, str] | None:
    cleaned = text.strip()
    if not cleaned.startswith("@"):
        return None
    parts = cleaned.split(None, 1)
    username = parts[0]
    if telegram_admin.normalize_username(username) is None:
        return None
    name = parts[1].strip() if len(parts) > 1 else ""
    return username, name


async def _admin_list(db, page: int) -> tuple[str, list]:
    entities = (
        await db.scalars(
            select(m.User)
            .where(m.User.role == "ADMIN", m.User.active.is_(True) | m.User.telegram_id.is_not(None))
            .order_by(m.User.telegram_id.is_(None).asc(), m.User.name.asc(), m.User.id.asc())
            .offset(page * 8)
            .limit(9)
        )
    ).all()
    rows: list = []
    for adm in entities[:8]:
        if adm.telegram_id is not None and adm.active:
            badge = "👑 "
        elif adm.active:
            badge = "⏳ "
        else:
            badge = "⚪ "
        extra = f" ({adm.telegram_username})" if adm.telegram_username else (f" (@{adm.login})" if adm.login else "")
        rows.append([(f"{badge}{adm.name}{extra}"[:60], "adminview:" + adm.id)])
    if page:
        rows.append([("⬅️ Oldingi", f"admins:{page - 1}")])
    if len(entities) > 8:
        rows.append([("➡️ Keyingi", f"admins:{page + 1}")])
    rows.append([("➕ Admin qo‘shish", "addadmin"), ("🔐 Web adminni ulash", "linkadmin")])
    return (
        "<b>👑 Telegram va Web adminlar</b>\n\n"
        "👑 — Telegramga ulangan · ⏳ — Taklif havolasi kutilmoqda",
        rows + HOME,
    )


def _admin_detail_card(target: m.User, actor: m.User, *, notice: str = "") -> tuple[str, list]:
    status_line = "🟢 Telegramga ulangan" if target.telegram_id is not None else "⏳ Telegramga ulanmagan"
    active_line = "Faol" if target.active else "Nofaol"
    lines = [
        *([notice, ""] if notice else []),
        f"<b>👑 {escape(target.name)}</b>",
        f"Holati: {active_line} · {status_line}",
        f"🆔 Telegram ID: <code>{target.telegram_id}</code>" if target.telegram_id is not None else "🆔 Telegram ID: ulanmagan",
        f"👤 Telegram username: {escape(target.telegram_username or '—')}",
        f"🌐 Web login: {escape(target.login)}" if target.login else "🌐 Web login: yo‘q (faqat Telegram bot)",
    ]
    rows: list = []
    if target.active and target.telegram_id is None:
        rows.append([("🔗 Taklif havolasi berish", "admininvite:" + target.id)])
    if target.id != actor.id and (target.telegram_id is not None or target.login is None):
        rows.append([("❌ Adminlikdan olish", f"admindetach:{target.id}:{target.version}")])
    rows.append([("⬅️ Adminlar ro‘yxati", "admins:0")])
    return "\n".join(lines), rows + HOME


def _flavor_choices(product: m.Product) -> list[str]:
    if is_hot_dog_product(product):
        return product_flavors(product)
    return list(dict.fromkeys([*PRESET_FLAVORS, *product.flavors]))


def _flavors_card(product: m.Product) -> tuple[str, list]:
    choices = _flavor_choices(product)
    flavors = product_flavors(product)
    label = product_flavor_label(product, plural=True)
    emoji = "🥖" if is_hot_dog_product(product) else "🍯"
    text = f"<b>{emoji} {escape(product.name)} · {label}ni boshqarish</b>\nJoriy {label.lower()}: {escape(' / '.join(flavors))}"
    rows = [
        [(f"{'🟢' if fl in flavors else '⚪'} {fl}", f"tf:{product.id}:{idx}:{product.version}")]
        for idx, fl in enumerate(choices)
    ]
    rows.append([("✏️ Yangi ta’mlar yozish", f"ef:{product.id}:{product.version}")])
    rows.append([("⬅️ Mahsulotga qaytish", "product:" + product.id)])
    return text, rows + HOME


async def _build_product_card(db, product: m.Product) -> tuple[str, list]:
    payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
    category = await get(db, m.Category, product.category_id)
    sale_status = "Faol (sotuvda)" if product.active else "Qoralama (sotuv yopiq)"
    menu_status = "Menyuda ko‘rinadi" if product.menu_visible else "Menyuda yashirin"
    temps_text = " / ".join(temp_label(t) for t in ordered_temperatures(product.temperatures))
    flavors = product_flavors(product)
    flavor_label = product_flavor_label(product, plural=True)
    flavor_emoji = "🥖" if is_hot_dog_product(product) else "🍯"
    sorted_variants = sorted(payload["variants"], key=lambda v: (SIZE_ORDER.get(v["size"], 99), v["price"], v["size"]))
    coffee = is_coffee_product(product, category)
    single_fixed_m = len(sorted_variants) == 1 and sorted_variants[0]["size"] == "M" and not coffee
    size_emoji = product_size_emoji(product)
    price_lines = [
        f"💵 Narx: {money(v['price'])}" if single_fixed_m else f"{size_emoji} {size_label(v['size'])}: {money(v['price'])}"
        for v in sorted_variants
    ]
    text = (
        f"<b>{product_emoji(product.name)} {escape(product.name)}</b>\n"
        f"📋 {escape(category.name)}\n"
        f"{escape(product.description)}\n"
        + ("\n".join(price_lines) + "\n" if price_lines else "")
        + f"Sotuv: {sale_status}\n"
        + f"Menyu: {menu_status}\n"
        + f"🌡 Harorat: {escape(temps_text)}\n"
        + f"{flavor_emoji} {flavor_label}: {escape(' / '.join(flavors))}"
    )
    rows: list = []
    for variant in sorted_variants:
        size, price = variant["size"], variant["price"]
        edit_label = (
            f"✏️ Narxni o‘zgartirish ({money(price)})"
            if single_fixed_m
            else f"✏️ {size_label(size)} narxini o‘zgartirish ({money(price)})"
        )
        row = [(edit_label, f"price:{product.id}:{size}:{product.version}")]
        if len(sorted_variants) > 1:
            row.append(("🗑 O‘chirish", f"dv:{product.id}:{size}:{product.version}"))
        rows.append(row)
    existing_sizes = {v["size"] for v in sorted_variants}
    if not sorted_variants:
        if product.price_min is not None and product.price_max is not None:
            text += f"\nNarx diapazoni: {money(product.price_min)} – {money(product.price_max)}"
        else:
            text += "\nNarxi tez orada belgilanadi (belgilanmagan)"
        for sz, lbl in (("S", "Kichik (S)"), ("L", "Katta (L)"), ("M", "Asosiy narx (M)")):
            rows.append([(f"➕ {lbl} narx belgilash", f"price:{product.id}:{sz}:{product.version}")])
    else:
        for sz in ("S", "L"):
            if sz not in existing_sizes and (coffee or "M" not in existing_sizes):
                rows.append([(f"➕ {size_label(sz)} ({sz}) narx belgilash", f"price:{product.id}:{sz}:{product.version}")])
    rows.append([
        (f"{'🟢' if t in product.temperatures else '⚪'} {'🔥' if t == 'HOT' else '🧊'} {temp_label(t)}", f"tt:{product.id}:{t}:{product.version}")
        for t in ("HOT", "COLD")
    ])
    flavor_label = product_flavor_label(product, plural=True)
    flavor_emoji = "🥖" if is_hot_dog_product(product) else "🍯"
    rows.append([(f"{flavor_emoji} {flavor_label}ni boshqarish", "flavors:" + product.id)])
    if product.active or sorted_variants:
        rows.append([("❌ Faolsizlantirish" if product.active else "✅ Faollashtirish", f"toggle:{product.id}:{product.version}")])
    rows.append([("🙈 Menyudan yashirish" if product.menu_visible else "👁 Menyuda ko‘rsatish", f"menuvis:{product.id}:{product.version}")])
    rows += [[("🖼 Rasmni o‘zgartirish", f"photo:{product.id}:{product.version}")]] + HOME
    return text, rows


@router.callback_query(F.data.startswith("a:"))
async def on_callback(query: CallbackQuery, state: FSMContext, bot):
    if not isinstance(query.message, Message) or query.message.chat.type != "private" or query.message.chat.id != query.from_user.id:
        await query.answer("Faqat shaxsiy chatda", show_alert=True)
        return
    try:
        result: tuple[str, list]
        parts = (query.data or "")[2:].split(":")
        action = parts[0]
        message = query.message
        bot_username = None
        if action == "admininvite":
            bot_username = (await bot.get_me()).username
            require(bool(bot_username), "BOT_USERNAME_MISSING", "Bot username aniqlanmadi")
            assert bot_username is not None
        async with SessionFactory.begin() as db:
            actor = await telegram_admin.principal(db, query.from_user.id, getattr(query.from_user, "username", None))
            if action == "home":
                await state.clear()
                result = await dashboard(db, actor)
            elif action == "admins":
                await state.clear()
                page = max(0, int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else 0
                result = await _admin_list(db, page)
            elif action == "addadmin":
                await state.clear()
                result = (
                    "<b>➕ Yangi admin qo‘shish</b>\n\n"
                    "Bot ichidan yangi admin qo‘shish usulini tanlang:\n"
                    "• <b>Telegram ID / Username / Kontakt</b> — raqamli ID, @username kiriting, kontakt yuboring yoki xabarini forward qiling. Username bo‘yicha topish uchun u odam botga oldin /start yuborgan bo‘lishi kerak.\n"
                    "• <b>Taklif havolasi</b> — faqat ismini kiriting, 20 daqiqalik bir martalik havola beriladi.\n"
                    "• <b>Web adminni ulash</b> — web panelda ochilgan adminni bog‘lash.",
                    [
                        [("🆔 Telegram ID / Kontakt bilan", "addadmin_id")],
                        [("🔗 Taklif havolasi (tezkor)", "addadmin_link")],
                        [("🔐 Web panel adminini ulash", "linkadmin")],
                        [("⬅️ Adminlar ro‘yxati", "admins:0")],
                    ] + HOME,
                )
            elif action == "addadmin_id":
                await state.set_state("admin_add_id")
                result = (
                    "<b>🆔 Yangi adminning Telegram ID sini yuboring</b>\n\n"
                    "Quyidagilardan birini yuboring:\n"
                    "• Raqamli Telegram ID: <code>123456789</code>\n"
                    "• Telegram username: <code>@ali_user</code> (u odam botga oldin /start yuborgan bo‘lishi kerak)\n"
                    "• ID va ism: <code>123456789 Ali</code>\n"
                    "• Yangi adminning <b>kontaktini</b> yoki biror <b>xabarini forward</b> qiling\n\n"
                    "ℹ️ Username bo‘yicha topish uchun u foydalanuvchi botga avval /start yuborgan bo‘lishi kerak. Topilmasa bir martalik taklif havolasidan foydalaning.",
                    [[("🔗 Taklif havolasi yaratish", "addadmin_link")], [("⬅️ Orqaga", "addadmin")]] + HOME,
                )
            elif action == "addadmin_link":
                await state.set_state("admin_add_link")
                result = (
                    "<b>🔗 Yangi admin uchun tezkor havola</b>\n\n"
                    "Yangi adminning ismini yozing (masalan: <code>Sardor</code>).\n"
                    "Bot bergan havolani unga yuborsangiz, bosishi bilan Telegram ID si avtomatik ulanadi.",
                    [[("⬅️ Orqaga", "addadmin")]] + HOME,
                )
            elif action == "adminview":
                target = await get(db, m.User, parts[1])
                require(target.role == "ADMIN", "ADMIN_REQUIRED", "Admin topilmadi")
                result = _admin_detail_card(target, actor)
            elif action == "admindetach":
                target = await get(db, m.User, parts[1])
                require(target.role == "ADMIN", "ADMIN_REQUIRED", "Admin topilmadi")
                require(target.id != actor.id, "SELF_MODIFICATION", "O‘z admin huquqingizni olib tashlay olmaysiz", 409)
                await state.set_data({"action": "admindetach", "identity": target.id, "version": int(parts[2]), "owner": actor.id})
                await state.set_state("admin_confirm")
                result = (
                    f"<b>❌ {escape(target.name)}</b> adminlik huquqidan olinsinmi?",
                    [[("✅ Tasdiqlash", "yes")], [("⬅️ Bekor qilish", "adminview:" + target.id)]] + HOME,
                )
            elif action == "linkadmin":
                await state.set_state("admin_link_search")
                result = (
                    "Web panelda yaratilgan faol adminning ismi yoki loginini kiriting. "
                    "Telegram username emas, web paneldagi login bo‘yicha ham qidirish mumkin.",
                    HOME,
                )
            elif action == "admininvite":
                target, token = await telegram_admin.issue_for_user(db, actor, parts[1])
                invite = f"https://t.me/{bot_username}?start=admin_{token}"
                await state.clear()
                result = (
                    f"<b>🔐 {escape(target.name)} uchun bir martalik admin havolasi</b>\n"
                    "Havolani yangi adminning o‘ziga yuboring; u 20 daqiqada eskiradi.\n"
                    f"{invite}",
                    [[("👑 Adminlar", "admins:0")]] + HOME,
                )
            elif action == "list":
                status, page = parts[1], int(parts[2])
                stmt = orders.visible_orders(actor)
                stmt = stmt.where(m.Order.status.notin_(["COMPLETED", "CANCELLED"])) if status == "ACTIVE" else stmt.where(m.Order.status == status)
                entities = (await db.scalars(stmt.order_by(m.Order.created_at.desc(), m.Order.id).offset(page*8).limit(9))).all()
                rows = [[(p.number+" · "+money(p.total), "order:"+p.id)] for p in entities[:8]]
                if page:
                    rows.append([("⬅️ Oldingi", f"list:{status}:{page-1}")])
                if len(entities) > 8:
                    rows.append([("➡️ Keyingi", f"list:{status}:{page+1}")])
                result = ("<b>📦 Buyurtmalar</b>"+("\nHozircha buyurtma yo‘q" if not entities else ""), rows+HOME)
            elif action == "order":
                result = await order_card(db, actor, parts[1])
            elif action == "location":
                order = await get(db, m.Order, parts[1])
                await orders.access(db, actor, order)
                address = order.address_snapshot or {}
                require(address.get("latitude") is not None and address.get("longitude") is not None, "LOCATION_UNAVAILABLE", "GPS mavjud emas")
                await message.answer_location(latitude=address["latitude"], longitude=address["longitude"])
                result = await order_card(db, actor, order.id)
            elif action == "payment":
                result = await payment_card(db, actor, parts[1])
            elif action == "payments":
                page = int(parts[1])
                entities = (await db.scalars(select(m.Payment).where(m.Payment.status.in_(["PENDING_VERIFICATION", "UNPAID"])).order_by(m.Payment.created_at.desc(), m.Payment.id).offset(page*8).limit(9))).all()
                rows = [[(money(p.amount)+" · "+p.status, "payment:"+p.id)] for p in entities[:8]]
                if page:
                    rows.append([("⬅️ Oldingi", f"payments:{page-1}")])
                if len(entities) > 8:
                    rows.append([("➡️ Keyingi", f"payments:{page+1}")])
                result = ("<b>🧾 To‘lovlar</b>"+("\nTo‘lov yo‘q" if not entities else ""), rows+HOME)
            elif action == "receipt":
                receipt = await get(db, m.Receipt, parts[1])
                payment = await get(db, m.Payment, receipt.payment_id)
                await payments.access(db, actor, payment)
                send = message.answer_photo if receipt.content_type.startswith("image/") else message.answer_document
                await send(FSInputFile(files.resolve(receipt.path)), caption="Haqiqiy chek · "+money(payment.amount))
                result = await payment_card(db, actor, payment.id)
            elif action in orders.ACTIONS or action in {"approve", "reject", "confirm-cash"}:
                identity, version = parts[1], int(parts[2])
                await state.set_data({"action": action, "identity": identity, "version": version, "owner": actor.id})
                await state.set_state("admin_reason" if action in {"cancel", "reject"} else "admin_confirm")
                result = ("Sababni yozing" if action in {"cancel", "reject"} else "<b>Amalni tasdiqlang.</b>\nTo‘lov bo‘lsa, mablag‘ haqiqatan olinganini tekshiring.", HOME if action in {"cancel", "reject"} else [[("✅ Tasdiqlash", "yes")]]+HOME)
            elif action == "yes":
                data = await state.get_data()
                require(await state.get_state() == "admin_confirm" and data.get("owner") == actor.id, "CONFIRM_EXPIRED", "Amalni qayta tanlang")
                operation = data["action"]
                if operation in orders.ACTIONS:
                    entity = await orders.transition(db, actor, data["identity"], operation, s.Action(version=data["version"], reason=data.get("reason", "")))
                    result = await order_card(db, actor, entity.id)
                elif operation in {"approve", "reject", "confirm-cash"}:
                    payment = await get(db, m.Payment, data["identity"])
                    await payments.act(db, actor, payment.id, operation, s.PaymentAction(version=data["version"], reason=data.get("reason", ""), amount=payment.amount), "telegram-"+query.id)
                    result = await payment_card(db, actor, payment.id)
                elif operation == "price":
                    product = await get(db, m.Product, data["identity"])
                    payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
                    variants = list(payload["variants"])
                    target_size = data["size"]
                    updated = False
                    for variant in variants:
                        if variant["size"] == target_size:
                            variant["price"] = data["new_price"]
                            updated = True
                    if not updated:
                        variants.append({"size": target_size, "price": data["new_price"]})
                    variants.sort(key=lambda v: (SIZE_ORDER.get(v["size"], 99), v["price"], v["size"]))
                    body = s.ProductPatch(
                        **{k: payload[k] for k in s.ProductIn.model_fields if k not in {"variants", "active", "menu_visible", "price_min", "price_max"}},
                        variants=variants,
                        active=True,
                        menu_visible=True,
                        price_min=None,
                        price_max=None,
                        version=data["version"],
                    )
                    await catalog.execute("products", "update", db, actor, id=product.id, body=body)
                    result = ("✅ Narx saqlandi va mahsulot sotuvga tayyor!", [[("☕ Mahsulotga qaytish", "product:" + product.id)]] + HOME)
                elif operation == "admindetach":
                    removed = await telegram_admin.remove_admin(db, actor, data["identity"], data["version"])
                    result = (
                        f"✅ {escape(removed.name)} Telegram adminligidan olib tashlandi",
                        [[("👑 Adminlar", "admins:0")]] + HOME,
                    )
                elif operation == "unlink":
                    await telegram_admin.unlink_user(db, actor.id)
                    result = ("🔐 Telegram admin ulanishi bekor qilindi", [])
                else:
                    require(False, "INVALID_ACTION", "Amal mavjud emas")
                await state.clear()
            elif action == "categories":
                page = int(parts[1])
                entities = (await db.scalars(select(m.Category).order_by(m.Category.sort_order, m.Category.id).offset(page*8).limit(9))).all()
                rows = [[(("☕ " if p.active else "⚪ ")+p.name, "category:"+p.id+":0")] for p in entities[:8]]
                if page:
                    rows.append([("⬅️ Oldingi", f"categories:{page-1}")])
                if len(entities) > 8:
                    rows.append([("➡️ Keyingi", f"categories:{page+1}")])
                result = ("<b>☕ Kategoriyalar</b>", rows+HOME)
            elif action in {"products", "category"}:
                page = int(parts[1] if action == "products" else parts[2])
                category = await get(db, m.Category, parts[1]) if action == "category" else None
                stmt = select(m.Product)
                if category:
                    stmt = stmt.where(m.Product.category_id == category.id)
                entities = (await db.scalars(stmt.order_by(m.Product.sort_order.asc(), m.Product.name.asc(), m.Product.id.asc()).offset(page*8).limit(9))).all()
                prefix = "category:"+category.id if category else "products"
                rows = [[(("🟢 " if p.active else "⚪ ")+p.name, "product:"+p.id)] for p in entities[:8]]
                if page:
                    rows.append([("⬅️ Oldingi", f"{prefix}:{page-1}")])
                if len(entities) > 8:
                    rows.append([("➡️ Keyingi", f"{prefix}:{page+1}")])
                rows += [[("📋 Kategoriyalar", "categories:0")]]
                result = ("<b>☕ "+escape(category.name if category else "Mahsulotlar")+"</b>"+("\nMahsulot yo‘q" if not entities else ""), rows+HOME)
            elif action == "product":
                product = await get(db, m.Product, parts[1])
                await send_product_preview(message, catalog.resolve_product_image(product), caption=escape(product.name), product_id=product.id, image_path=product.image_path)
                result = await _build_product_card(db, product)
            elif action == "flavors":
                product = await get(db, m.Product, parts[1])
                result = _flavors_card(product)
            elif action in {"price", "photo", "toggle", "menuvis", "dv", "tt", "tf", "ef"}:
                product = await get(db, m.Product, parts[1])
                if action == "toggle":
                    payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
                    require(product.active or bool(payload["variants"]), "UNPRICED_PRODUCT", "Avval mahsulot narxini tasdiqlang")
                    body = s.ProductPatch(**{k: payload[k] for k in s.ProductIn.model_fields if k != "active"}, active=not product.active, version=int(parts[2]))
                    await catalog.execute("products", "update", db, actor, id=product.id, body=body)
                    result = await _build_product_card(db, product)
                elif action == "menuvis":
                    common.version(product, int(parts[2]))
                    product.menu_visible = not product.menu_visible
                    audit(db, actor, "PRODUCT_MENU_VISIBILITY", product, menu_visible=product.menu_visible)
                    result = await _build_product_card(db, product)
                elif action == "dv":
                    payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
                    variants = [v for v in payload["variants"] if v["size"] != parts[2]]
                    require(len(variants) >= 1, "VARIANT_REQUIRED", "Kamida bitta o‘lcham narxi qolishi kerak")
                    body = s.ProductPatch(
                        **{k: payload[k] for k in s.ProductIn.model_fields if k != "variants"},
                        variants=variants,
                        version=int(parts[3]),
                    )
                    await catalog.execute("products", "update", db, actor, id=product.id, body=body)
                    result = await _build_product_card(db, product)
                elif action == "tt":
                    payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
                    temp = parts[2]
                    require(temp in {"HOT", "COLD"}, "INVALID_TEMPERATURE", "Harorat noto‘g‘ri")
                    temps = list(payload["temperatures"])
                    if temp in temps:
                        temps = [t for t in temps if t != temp]
                    else:
                        temps.append(temp)
                    require(len(temps) >= 1, "TEMPERATURE_REQUIRED", "Kamida bitta harorat qolishi kerak")
                    body = s.ProductPatch(
                        **{k: payload[k] for k in s.ProductIn.model_fields if k != "temperatures"},
                        temperatures=cast(list[Literal["HOT", "COLD"]], ordered_temperatures(temps)),
                        version=int(parts[3]),
                    )
                    await catalog.execute("products", "update", db, actor, id=product.id, body=body)
                    result = await _build_product_card(db, product)
                elif action == "tf":
                    payload = s.ProductOut.model_validate(await catalog.product_out(db, product)).model_dump()
                    choices = _flavor_choices(product)
                    idx = int(parts[2])
                    require(0 <= idx < len(choices), "INVALID_FLAVOR", "Ta’m mavjud emas")
                    chosen = choices[idx]
                    flavors = list(payload["flavors"])
                    if chosen in flavors:
                        flavors = [f for f in flavors if f != chosen]
                    else:
                        flavors.append(chosen)
                    require(len(flavors) >= 1, "FLAVOR_REQUIRED", "Kamida bitta ta’m qolishi kerak")
                    body = s.ProductPatch(
                        **{k: payload[k] for k in s.ProductIn.model_fields if k != "flavors"},
                        flavors=flavors,
                        version=int(parts[3]),
                    )
                    await catalog.execute("products", "update", db, actor, id=product.id, body=body)
                    result = _flavors_card(product)
                elif action == "ef":
                    await state.set_data({"owner": actor.id, "product_id": product.id, "version": int(parts[2])})
                    await state.set_state("admin_flavors")
                    label = product_flavor_label(product, plural=True)
                    examples = "Non, Baton" if is_hot_dog_product(product) else "Klassik, Karamel, Vanil"
                    result = (f"{label}ni vergul bilan yozing (masalan: {examples})", [[("⬅️ Orqaga", "flavors:" + product.id)]] + HOME)
                else:
                    target_size = parts[2] if action == "price" else "M"
                    await state.set_data({"owner": actor.id, "action": "price" if action == "price" else "photo", "identity": product.id, "product_id": product.id, "size": target_size, "version": int(parts[3] if action == "price" else parts[2])})
                    await state.set_state("admin_price" if action == "price" else "admin_photo")
                    prompt_text = f"{size_label(target_size)} ({target_size}) uchun narxni butun so‘mda yozing" if action == "price" else "Yangi mahsulot rasmini yuboring"
                    result = (prompt_text, [[("☕ Mahsulotga qaytish", "product:" + product.id)]] + HOME)
            elif action in {"customers", "searchpage"}:
                data = await state.get_data()
                result = await customer_list(db, actor, int(parts[1]), data.get("customer_search", "") if action == "searchpage" else "")
            elif action == "search":
                await state.set_state("admin_search")
                result = ("Mijoz ismi yoki telefonini yozing", HOME)
            elif action == "customer":
                customer = await get(db, m.User, parts[1])
                require(customer.role == "CUSTOMER", "INVALID_CUSTOMER", "Mijozni tanlang")
                page = int(parts[2]) if len(parts) > 2 else 0
                entities = (await db.scalars(select(m.Order).where(m.Order.customer_id == customer.id).order_by(m.Order.created_at.desc(), m.Order.id).offset(page*8).limit(9))).all()
                rows = [[(p.number, "order:"+p.id)] for p in entities[:8]]
                if page:
                    rows.append([("⬅️ Oldingi", f"customer:{customer.id}:{page-1}")])
                if len(entities) > 8:
                    rows.append([("➡️ Keyingi", f"customer:{customer.id}:{page+1}")])
                result = (f"<b>👤 {escape(customer.name)}</b>\n📞 {escape(customer.phone or 'Telefon yo‘q')}", rows+HOME)
            elif action == "contact":
                customer = await get(db, m.User, parts[1])
                require(customer.role == "CUSTOMER" and bool(customer.phone), "CONTACT_UNAVAILABLE", "Telefon mavjud emas")
                await message.answer_contact(phone_number=customer.phone, first_name=customer.name[:100])
                result = ("📞 Mijoz kontakti", HOME)
            elif action == "support":
                page = int(parts[1])
                entities = (await db.scalars(select(m.Support).where(m.Support.closed.is_(False)).order_by(m.Support.created_at.desc(), m.Support.id).offset(page*8).limit(9))).all()
                rows = [[(p.text[:55], "ticket:"+p.id)] for p in entities[:8]]
                if page:
                    rows.append([("⬅️ Oldingi", f"support:{page-1}")])
                if len(entities) > 8:
                    rows.append([("➡️ Keyingi", f"support:{page+1}")])
                result = ("<b>💬 Ochiq murojaatlar</b>"+("\nMurojaat yo‘q" if not entities else ""), rows+HOME)
            elif action in {"ticket", "reply", "close"}:
                entity = await get(db, m.Support, parts[1])
                if action == "reply":
                    await state.set_data({"support_id": entity.id, "version": entity.version})
                    await state.set_state("admin_reply")
                    result = ("Mijozga javob yozing", HOME)
                elif action == "close":
                    await admin.execute("support", "close", db, actor, id=entity.id, body=s.Version(version=int(parts[2])))
                    result = ("✅ Murojaat yopildi", HOME)
                else:
                    result = (f"<b>💬 Murojaat</b>\n{escape(entity.text)}\n{escape(str(entity.replies))[:2000]}", [[("Javob berish", "reply:"+entity.id), ("Yopish", f"close:{entity.id}:{entity.version}")]]+HOME)
            elif action == "stats":
                today = datetime.now(TZ).date()
                period = parts[1]
                start = today-timedelta(days={"today": 0, "yesterday": 1, "week": 6, "month": 29}[period])
                end = start if period == "yesterday" else today
                summary = await reports.execute("summary", db, actor, date_from=start, date_to=end)
                products = await reports.execute("products", db, actor, date_from=start, date_to=end)
                text = f"<b>📊 COFFEEUP | HISOBOT</b>\n{start:%d.%m.%Y} – {end:%d.%m.%Y}\n\nTushum: {money(summary['collected_revenue'])}\nQaytarilgan: {money(summary['refunded'])}\nTasdiqlanmagan: {money(summary['unpaid'])}\nO‘rtacha to‘langan buyurtma: {money(summary['average_order_value'])}\nChegirmalar: {money(summary['discount_total'])}\nSarflangan bonuslar: {money(summary['bonus_spent_total'])}\n\nBuyurtmalar: {summary['orders']}\nFaol mijozlar: {summary['active_customers']}\n\n<b>Ko‘p sotilgan mahsulotlar</b>"
                for row in sorted(products, key=lambda p: (-p['quantity'], p['key']))[:5]:
                    product = await get(db, m.Product, row['key'])
                    text += f"\n{escape(product.name)}: {row['quantity']} ta · {row['orders']} buyurtma"
                for status, count in summary['order_status_counts'].items():
                    text += f"\n{STATUSES[status]}: {count}"
                for method, label in (("CASH", "💵 Naqd"), ("CARD_TRANSFER", "💳 Karta"), ("QR_TRANSFER", "📱 QR")):
                    text += f"\n{label}: {money(summary['payment_method_revenue'][method])}"
                result = (text, [[("Bugun", "stats:today"), ("Kecha", "stats:yesterday")], [("Haftalik", "stats:week"), ("Oylik", "stats:month")]]+HOME)
            elif action in {"settings", "notifications", "pref"}:
                pref = await telegram_admin.preferences(db, actor)
                if action == "pref":
                    require(parts[1] in {"new_orders", "receipts", "support", "completed"}, "INVALID_SETTING", "Sozlama mavjud emas")
                    setattr(pref, parts[1], not getattr(pref, parts[1]))
                rows = [[(("🟢 " if getattr(pref, key) else "⚪ ")+label, "pref:"+key)] for key, label in [("new_orders", "Yangi buyurtmalar"), ("receipts", "Cheklar"), ("support", "Murojaatlar"), ("completed", "Yakunlanganlar")]]
                result = ("<b>⚙️ Xabarnoma sozlamalari</b>", rows+[[('🔐 Telegram ulanishini bekor qilish', 'unlink')]]+HOME)
            elif action == "unlink":
                await state.set_data({"action": "unlink", "owner": actor.id})
                await state.set_state("admin_confirm")
                result = ("Telegram admin ulanishi bekor qilinsinmi?", [[("Tasdiqlash", "yes")]]+HOME)
            else:
                require(False, "INVALID_ACTION", "Amal mavjud emas")
                return
        await query.answer()
        await display(message, *result, edit=True)
    except (DomainError, ValueError, KeyError, IndexError) as exc:
        text = exc.message if isinstance(exc, DomainError) else "Tanlov eskirgan. /admin orqali qayta oching."
        await query.answer(text[:180], show_alert=True)
