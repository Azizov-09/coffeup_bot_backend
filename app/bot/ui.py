from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup


def inline(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=data) for label, data in row] for row in rows])


MENU = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="Kofe buyurtma qilish"), KeyboardButton(text="Mening savatim")],
    [KeyboardButton(text="Buyurtmalarim"), KeyboardButton(text="Sevimlilar")],
    [KeyboardButton(text="Bonuslarim"), KeyboardButton(text="Aksiyalar")],
    [KeyboardButton(text="Filiallar"), KeyboardButton(text="Profilim")],
    [KeyboardButton(text="Operator bilan aloqa"), KeyboardButton(text="Telefonni ulashish", request_contact=True)],
    [KeyboardButton(text="Bosh menyu"), KeyboardButton(text="Bekor qilish")],
], resize_keyboard=True)
LOCATION = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Joylashuvni yuborish", request_location=True)], [KeyboardButton(text="Bekor qilish")]], resize_keyboard=True)
