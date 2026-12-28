"""Defaults and presentation for business contact and catalog selections."""
import re
from collections.abc import Sequence
from typing import Any, Protocol

DEFAULT_CONTACT_PHONE = "+998990824411"

SIZE_ORDER: dict[str, int] = {"S": 0, "M": 1, "L": 2}
SIZE_LABELS: dict[str, str] = {"S": "Kichik", "M": "O‘rtacha", "L": "Katta"}
TEMP_LABELS: dict[str, str] = {"HOT": "Issiq", "COLD": "Sovuq"}
TEMP_BUTTON_LABELS: dict[str, str] = {"HOT": "🔥 Issiq", "COLD": "🧊 Sovuq"}
SUGAR_LABELS: dict[int, str] = {0: "Shakarsiz", 1: "Kam", 2: "O‘rtacha", 3: "Ko‘p"}

COFFEE_CATEGORY_MARKERS = ("kofe", "coffee")
COFFEE_NAME_MARKERS = ("kofe", "coffee", "espresso", "amerikano", "americano", "latte", "kapuchino", "cappuccino")
DESSERT_CATEGORY_MARKERS = ("desert", "dessert", "shirinlik", "tort", "pishiriq")
HOT_DOG_BREAD_CHOICES = ["Non", "Baton"]


class _VariantLike(Protocol):
    size: str
    price: int


def normalize_contact_phone(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Contact phone must be an international phone number")
    phone = re.sub(r"[ ()-]", "", value.strip())
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        raise ValueError("Contact phone must be an international phone number")
    return phone


def display_contact_phone(phone: str) -> str:
    if phone.startswith("+998") and len(phone) == 13:
        return f"+998 ({phone[4:6]}) {phone[6:9]}-{phone[9:11]}-{phone[11:13]}"
    return phone


def size_label(size: str) -> str:
    return SIZE_LABELS.get(size, size)


def temp_label(temperature: str) -> str:
    return TEMP_LABELS.get(temperature, temperature)


def sugar_label(level: int) -> str:
    return SUGAR_LABELS.get(level, f"{level} qoshiq")


def sort_variants[T: _VariantLike](variants: Sequence[T]) -> list[T]:
    return sorted(variants, key=lambda v: (SIZE_ORDER.get(v.size, 99), v.price, v.size))


def ordered_temperatures(temperatures: Sequence[str]) -> list[str]:
    unique = list(dict.fromkeys(temperatures))
    preferred = [t for t in ("HOT", "COLD") if t in unique]
    return preferred + [t for t in unique if t not in preferred]


def is_dessert_category(category: Any | None) -> bool:
    name = (getattr(category, "name", "") or "").strip().lower()
    return any(marker in name for marker in DESSERT_CATEGORY_MARKERS)


def is_coffee_product(product: Any, category: Any | None = None) -> bool:
    cat_name = (getattr(category, "name", "") or "").strip().lower()
    if any(marker in cat_name for marker in COFFEE_CATEGORY_MARKERS):
        return True
    prod_name = (getattr(product, "name", "") or "").strip().lower()
    return any(marker in prod_name for marker in COFFEE_NAME_MARKERS)


def is_hot_dog_product(product: Any) -> bool:
    name = getattr(product, "name", product) or ""
    compact = "".join(char for char in str(name).casefold() if char.isalnum())
    return compact.startswith("hotdog")


def product_flavors(product: Any) -> list[str]:
    flavors = list(getattr(product, "flavors", None) or ["Klassik"])
    if is_hot_dog_product(product) and flavors == ["Klassik"]:
        return HOT_DOG_BREAD_CHOICES.copy()
    return flavors


def product_flavor_label(product: Any, *, plural: bool = False) -> str:
    if is_hot_dog_product(product):
        return "Non turlari" if plural else "Non turi"
    return "Ta’mlar" if plural else "Ta’m"


def product_size_emoji(product: Any) -> str:
    return "🌭" if is_hot_dog_product(product) else "🥤"


def supports_sugar(product: Any, category: Any | None = None) -> bool:
    if is_dessert_category(category):
        return False
    levels = getattr(product, "sugar_levels", None) or []
    if len(levels) <= 1:
        return False
    return is_coffee_product(product, category)
