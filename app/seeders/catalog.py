from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import models as m
from app.seeders.base import ensure

PRODUCTS = [
    ("americano", "Americano", "Espresso va issiq suv. Kofening tiniq ta’mi va xushbo‘y ifori.", "classic", ["HOT", "COLD"], [("S", 18000), ("M", 22000), ("L", 26000)]),
    ("cappuccino", "Cappuccino", "Espresso, iliq sut va mayin ko‘pik. Muvozanatli klassika.", "classic", ["HOT"], [("S", 24000), ("M", 28000), ("L", 32000)]),
    ("latte", "Latte", "Espresso va ko‘proq sut. Yumshoq, qaymoqsimon ta’m.", "classic", ["HOT", "COLD"], [("S", 26000), ("M", 30000), ("L", 34000)]),
    ("mocha", "Mocha", "Espresso, shokolad va sut. Shirin kayfiyat uchun.", "classic", ["HOT"], [("S", 28000), ("M", 32000), ("L", 36000)]),
    ("ice-latte", "Ice Latte", "Espresso, sovuq sut va muz. Salqin tanaffus uchun.", "cold", ["COLD"], [("M", 30000), ("L", 34000)]),
]


async def seed(db: AsyncSession) -> dict[str, str]:
    branch = await ensure(db, "branch:tashkent", m.Branch, {
        "name": "COFFEEUP · Toshkent", "address": "Toshkent · demo filial", "latitude": 41.3111,
        "longitude": 69.2797, "opens_at": "00:00", "closes_at": "00:00",
    }, m.Branch.name.in_(["COFFEEUP · Toshkent", "Development filial"]))
    if branch.delivery_fee != 0:
        branch.delivery_fee = 0
    categories = {}
    for key, name, aliases, position in [
        ("classic", "Klassik kofelar", ["Klassik kofelar", "Development kofe"], 1),
        ("cold", "Muzdek kofelar", ["Muzdek kofelar"], 2),
    ]:
        categories[key] = await ensure(db, "category:"+key, m.Category, {"name": name, "sort_order": position}, m.Category.name.in_(aliases) & m.Category.active.is_(True))
    ids = {"branch": branch.id}
    for key, name, description, category, temperatures, variants in PRODUCTS:
        aliases = [name, "Development Americano"] if key == "americano" else [name]
        product = await ensure(db, "product:"+key, m.Product, {
            "name": name, "description": description, "category_id": categories[category].id, "temperatures": temperatures,
        }, m.Product.name.in_(aliases) & m.Product.active.is_(True))
        ids[key] = product.id
        for size, price in variants:
            if not await db.scalar(select(m.Variant.id).where(m.Variant.product_id == product.id, m.Variant.size == size)):
                db.add(m.Variant(product_id=product.id, size=size, price=price))
        if not await db.get(m.ProductAvailability, (product.id, branch.id)):
            db.add(m.ProductAvailability(product_id=product.id, branch_id=branch.id))
        await db.flush()
    for key, name, kind, price in [("vanilla", "Vanil siropi", "SYRUP", 3000), ("caramel", "Karamel siropi", "SYRUP", 3000), ("espresso", "Qo‘shimcha espresso", "INGREDIENT", 5000)]:
        await ensure(db, "option:"+key, m.ProductOption, {"name": name, "kind": kind, "price": price}, m.ProductOption.name == name)
    if not await db.get(m.SystemSetting, "global"):
        db.add(m.SystemSetting(id="global"))
    for method in ("CASH", "CARD_TRANSFER", "QR_TRANSFER"):
        if not await db.scalar(select(m.PaymentSetting.id).where(m.PaymentSetting.method == method)):
            db.add(m.PaymentSetting(method=method))
    await db.flush()
    return ids
