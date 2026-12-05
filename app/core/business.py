"""Defaults and presentation for the contact phone stored in business settings."""
import re

DEFAULT_CONTACT_PHONE = "+998990824411"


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
