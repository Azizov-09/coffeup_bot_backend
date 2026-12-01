from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

MENU_ITEMS = [
    [("☕", "Kofe buyurtma qilish", "primary"), ("🛒", "Mening savatim", "success")],
    [("📦", "Buyurtmalarim", "primary"), ("❤️", "Sevimlilar", "primary")],
    [("🎁", "Bonuslarim", "success"), ("🔥", "Aksiyalar", "success")],
    [("📍", "Filiallar", "primary"), ("👤", "Profilim", "primary")],
    [("💬", "Operator bilan aloqa", "primary"), ("📱", "Telefonni ulashish", "success")],
    [("🏠", "Bosh menyu", "primary"), ("✖️", "Bekor qilish", "danger")],
]
MENU_LABELS = {f"{icon} {label}": label for row in MENU_ITEMS for icon, label, _ in row}


def normalize_menu_text(text: str) -> str:
    """Accept both the current keyboard and messages from older keyboards."""
    return MENU_LABELS.get(text, text)


def money(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " so‘m"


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
