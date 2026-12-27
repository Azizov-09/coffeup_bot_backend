import inspect
import io
import logging
from functools import lru_cache
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    BufferedInputFile,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.formatting import PhoneNumber, Text
from PIL import Image

from app.core.business import display_contact_phone, sugar_label

LOG = logging.getLogger(__name__)
PRODUCT_EMOJIS: dict[str, str] = {
    "sutli kokteyl": "🥛",
    "shokoladli kokteyl": "🍫",
    "moxito": "🍹",
    "mojito": "🍹",
    "amerikano": "☕",
    "americano": "☕",
    "latte": "☕",
    "kapuchino": "☕",
    "cappuccino": "☕",
    "ays latte": "🧊",
    "ice latte": "🧊",
    "iced latte": "🧊",
    "espresso": "☕",
    "medovik": "🍰",
    "brauni": "🍫",
    "brownie": "🍫",
    "kruasan": "🥐",
    "croissant": "🥐",
    "pirog": "🥧",
    "paxlava": "🍯",
    "baklava": "🍯",
    "hot dog": "🌭",
    "hot-dog": "🌭",
    "hotdog": "🌭",
    "choco fruit": "🍓",
    "bardak choy": "🫖",
    "limon choy": "🍋",
}


def product_emoji(name: str) -> str:
    normalized = name.strip().casefold()
    compact = "".join(char for char in normalized if char.isalnum())
    if compact == "hotdog":
        return "🌭"
    return PRODUCT_EMOJIS.get(normalized, "☕")


def product_button_label(name: str) -> str:
    return f"{product_emoji(name)} {name}"

MENU_ITEMS = [
    [("🛍️", "Buyurtma ber", "primary"), ("🛒", "Mening savatim", "success")],
    [("📦", "Buyurtmalarim", "primary"), ("❤️", "Sevimlilar", "primary")],
    [("🎁", "Bonuslarim", "success"), ("🔥", "Aksiyalar", "success")],
    [("📍", "Filiallar", "primary"), ("👤", "Profilim", "primary")],
    [("📞", "Aloqa", "primary")],
    [("💬", "Operator bilan aloqa", "primary"), ("📱", "Telefonni ulashish", "success")],
    [("🏠", "Bosh menyu", "primary"), ("✖️", "Bekor qilish", "danger")],
]
MENU_LABELS = {f"{icon} {label}": label for row in MENU_ITEMS for icon, label, _ in row}


def normalize_menu_text(text: str) -> str:
    """Accept both the current keyboard and messages from older keyboards."""
    return MENU_LABELS.get(text, text)


def money(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " so‘m"


def with_business_contact(text: str, phone: str) -> Text:
    """PhoneNumber builds Telegram's clickable phone entity with correct UTF-16 offsets."""
    return Text(text, "\n\n📞 Aloqa: ", PhoneNumber(display_contact_phone(phone)))


async def answer_with_contact(message: Message, text: str, phone: str, **kwargs: Any) -> Message:
    payload = with_business_contact(text, phone).as_kwargs()
    return await message.answer(payload.pop("text"), **payload, **kwargs)


def html_pages(text: str, limit: int = 3900) -> list[str]:
    """Split our HTML templates without cutting escaped text or formatting tags."""
    class Pages(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.pages: list[str] = []
            self.tags: list[str] = []
            self.part = ""

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)
            self.part += self.get_starttag_text() or f"<{tag}>"

        def handle_endtag(self, tag):
            self.part += f"</{tag}>"
            self.tags.pop()

        def handle_data(self, data):
            for char in data:
                encoded = escape(char, quote=False)
                closing = "".join(f"</{tag}>" for tag in reversed(self.tags))
                if len(self.part) + len(encoded) + len(closing) > limit:
                    self.pages.append(self.part + closing)
                    self.part = "".join(f"<{tag}>" for tag in self.tags)
                self.part += encoded

    parser = Pages()
    parser.feed(text)
    parser.close()
    return parser.pages + [parser.part]


async def send_styled(method, *args, reply_markup: InlineKeyboardMarkup, **kwargs):
    """Retry older Bot API servers with the same actions and ordinary buttons."""
    try:
        return await method(*args, reply_markup=reply_markup, **kwargs)
    except TelegramBadRequest as exc:
        if "style" not in str(exc).lower() or not any(
            getattr(button, "style", None) for row in reply_markup.inline_keyboard for button in row
        ):
            raise
        plain = reply_markup.model_dump(exclude_none=True)
        for row in plain["inline_keyboard"]:
            for button in row:
                button.pop("style", None)
        return await method(*args, reply_markup=InlineKeyboardMarkup.model_validate(plain), **kwargs)


def button(label: str, data: str) -> InlineKeyboardButton:
    action, _, value = data.partition(":")
    icons = {
        "branch": "📍", "branches": "📍", "cbranch": "📍", "category": "☕", "product": "☕", "page": "➡️",
        "menupage": "⬅️" if "Oldingi" in label else "➡️",
        "menu": "⬅️" if "Orqaga" in label else "☕",
        "stepback": "⬅️",
        "categories": "📋", "cart": "🛒", "edit": "✏️", "remove": "🗑️",
        "clearcart": "✅" if value == "yes" else "🗑️",
        "checkout": "🛍️", "pay": "💳", "receipt": "🧾", "cancel": "✖️",
        "review": "⭐", "repeat": "🔄", "orderpage": "📦", "size": "🥤",
        "flavor": "🍯" if "karamel" in label.lower() else ("🌼" if "vanil" in label.lower() else "☕"),
        "fav": "❤️", "temp": "🔥" if value == "HOT" else "🧊",
        "sugar": "🍬", "option": "✅" if label.startswith("✓") else "➕", "optdone": "✅",
        "add": "🛒", "fulfill": "🚶" if value == "PICKUP" else "🛵",
        "saved": "📍", "confirm": "✅", "consent": "🔕" if value == "0" else "🔔",
        "qty": "➖" if value.endswith(":-1") else "➕",
        "pickqty": "➖" if value == "-1" else ("➕" if value == "1" else "📦"),
    }
    style = "primary"
    if action in {"add", "confirm", "checkout", "pay", "optdone"} or (action == "option" and label.startswith("✓")):
        style = "success"
    if (
        action in {"cancel", "remove", "clearcart"}
        or (action == "qty" and value.endswith(":-1"))
        or (action == "pickqty" and value == "-1")
    ):
        style = "danger"
    if action == "qty":
        label = "Kamaytirish" if value.endswith(":-1") else "Ko‘paytirish"
    elif action == "sugar":
        label = sugar_label(int(value)) if value.lstrip("-").isdigit() else label
    elif action == "option":
        label = label.removeprefix("✓ ")
    elif action == "product":
        has_emoji_prefix = bool(label) and ord(label[0]) >= 0x2000
        text = label if has_emoji_prefix else product_button_label(label)
        return InlineKeyboardButton(text=text, callback_data=data, style=style)
    elif action == "pickqty":
        text = icons["pickqty"] if value in {"-1", "1"} else label
        return InlineKeyboardButton(text=text, callback_data=data, style=style)
    if action not in {"option", "sugar", "qty"} and bool(label) and ord(label[0]) >= 0x2000:
        return InlineKeyboardButton(text=label, callback_data=data, style=style)
    return InlineKeyboardButton(text=f"{icons.get(action, '🔹')} {label}", callback_data=data, style=style)


def inline(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button(label, data) for label, data in row] for row in rows])


@lru_cache(maxsize=64)
def _webp_to_jpeg(path_str: str, mtime_ns: int, size: int) -> bytes:
    with Image.open(path_str) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=88)
        return buf.getvalue()


def product_photo_input(path: Path) -> BufferedInputFile | FSInputFile:
    """Convert .webp assets to JPEG for broad Telegram sendPhoto compatibility."""
    if path.suffix.lower() == ".webp":
        stat = path.stat()
        return BufferedInputFile(_webp_to_jpeg(str(path), stat.st_mtime_ns, stat.st_size), filename=f"{path.stem}.jpg")
    return FSInputFile(path)


async def send_product_card(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup,
    media_path: Path | None,
    *,
    product_id: str = "",
    image_path: str | None = None,
) -> None:
    """Send product photo with details, or cleanly fall back to text without interrupting ordering."""
    if media_path is not None:
        try:
            photo = product_photo_input(media_path)
            await send_styled(
                message.answer_photo,
                photo,
                caption=html_pages(text, 1000)[0],
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return
        except (TelegramAPIError, OSError, ValueError) as exc:
            LOG.warning(
                "Telegram product photo failed; falling back to text product_id=%s image_path=%r resolved=%s error_type=%s error=%s",
                product_id,
                image_path,
                media_path,
                type(exc).__name__,
                exc,
            )
    await send_styled(message.answer, html_pages(text, 3900)[0], parse_mode="HTML", reply_markup=reply_markup)


async def safe_clear_markup(message: Message) -> None:
    """Remove stale inline buttons after finalizing an action when Telegram permits."""
    if not inspect.iscoroutinefunction(getattr(message, "edit_reply_markup", None)):
        return
    try:
        await message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest as exc:
        msg_err = str(exc).lower()
        if not any(token in msg_err for token in ("message is not modified", "can't be edited", "not found")):
            raise


async def send_product_preview(
    message: Message,
    media_path: Path | None,
    *,
    caption: str,
    product_id: str = "",
    image_path: str | None = None,
) -> None:
    """Best-effort preview photo for admin product views; logs errors without blocking card."""
    if media_path is None:
        return
    try:
        await message.answer_photo(product_photo_input(media_path), caption=caption, parse_mode="HTML")
    except (TelegramAPIError, OSError, ValueError) as exc:
        LOG.warning(
            "Telegram admin product photo failed product_id=%s image_path=%r resolved=%s error_type=%s error=%s",
            product_id,
            image_path,
            media_path,
            type(exc).__name__,
            exc,
        )


async def edit_or_answer_card(message: Message, text: str, reply_markup: InlineKeyboardMarkup) -> None:
    """Edit message caption/text in place when supported, else send a fresh message."""
    if message.photo and inspect.iscoroutinefunction(getattr(message, "edit_caption", None)):
        try:
            await send_styled(
                message.edit_caption,
                caption=html_pages(text, 1000)[0],
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return
        except TelegramBadRequest as exc:
            msg_err = str(exc).lower()
            if "message is not modified" in msg_err:
                return
            if "can't be edited" not in msg_err and "not found" not in msg_err:
                raise
    elif message.text and inspect.iscoroutinefunction(getattr(message, "edit_text", None)):
        try:
            await send_styled(
                message.edit_text,
                html_pages(text, 3900)[0],
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return
        except TelegramBadRequest as exc:
            msg_err = str(exc).lower()
            if "message is not modified" in msg_err:
                return
            if "can't be edited" not in msg_err and "not found" not in msg_err:
                raise
    await send_styled(message.answer, html_pages(text, 3900)[0], parse_mode="HTML", reply_markup=reply_markup)


MENU = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text=f"{icon} {label}", style=style, request_contact=True if label == "Telefonni ulashish" else None)
     for icon, label, style in row] for row in MENU_ITEMS
], resize_keyboard=True, is_persistent=True, input_field_placeholder="☕ Bugun qaysi kofeni tanlaysiz?")
CONTACT = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="📱 Telefonni yuborish", request_contact=True, style="success")],
    [KeyboardButton(text="✖️ Bekor qilish", style="danger")],
], resize_keyboard=True, input_field_placeholder="Telefon tugmasini bosing")
LOCATION = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="📍 Joylashuvni yuborish", request_location=True, style="success")],
    [KeyboardButton(text="✖️ Bekor qilish", style="danger")],
], resize_keyboard=True, input_field_placeholder="Manzilni yozing yoki GPS yuboring")
