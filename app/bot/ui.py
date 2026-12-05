from html import escape
from html.parser import HTMLParser
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.formatting import PhoneNumber, Text

from app.core.business import display_contact_phone

MENU_ITEMS = [
    [("☕", "Kofe buyurtma qilish", "primary"), ("🛒", "Mening savatim", "success")],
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
        "branch": "📍", "category": "☕", "product": "☕", "page": "➡️",
        "categories": "📋", "cart": "🛒", "edit": "✏️", "remove": "🗑️",
        "checkout": "🛍️", "pay": "💳", "receipt": "🧾", "cancel": "✖️",
        "review": "⭐", "repeat": "🔄", "orderpage": "📦", "size": "🥤",
        "fav": "❤️", "temp": "🔥" if value == "HOT" else "🧊",
        "sugar": "🍬", "option": "✅" if label.startswith("✓") else "➕",
        "add": "🛒", "fulfill": "🚶" if value == "PICKUP" else "🛵",
        "saved": "📍", "confirm": "✅", "consent": "🔕" if value == "0" else "🔔",
        "qty": "➖" if value.endswith(":-1") else "➕",
    }
    style = "primary"
    if action in {"add", "confirm", "checkout", "pay"} or (action == "option" and label.startswith("✓")):
        style = "success"
    if action in {"cancel", "remove"} or (action == "qty" and value.endswith(":-1")):
        style = "danger"
    if action == "qty":
        label = "Kamaytirish" if value.endswith(":-1") else "Ko‘paytirish"
    elif action == "sugar":
        label = "Shakarsiz" if value == "0" else f"{value} qoshiq shakar"
    elif action == "option":
        label = label.removeprefix("✓ ")
    return InlineKeyboardButton(text=f"{icons.get(action, '🔹')} {label}", callback_data=data, style=style)


def inline(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button(label, data) for label, data in row] for row in rows])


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
