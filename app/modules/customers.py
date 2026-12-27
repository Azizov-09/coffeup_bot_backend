from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business import product_flavors
from app.core.errors import require
from app.db import models as m
from app.modules import catalog
from app.modules import schemas as s
from app.modules.common import get, version


async def cart(db: AsyncSession, user: m.User, lock: bool = False) -> m.Cart:
    # Unique user_id plus ON CONFLICT protects first-use concurrency.
    await db.execute(insert(m.Cart).values(id=m.uid(), user_id=user.id, created_at=m.now(), version=1).on_conflict_do_nothing(index_elements=[m.Cart.user_id]))
    stmt = select(m.Cart).where(m.Cart.user_id == user.id)
    result = await db.scalar(stmt.with_for_update().execution_options(populate_existing=True) if lock else stmt)
    assert result is not None
    return result


async def cart_out(db: AsyncSession, user: m.User) -> dict[str, Any]:
    entity = await cart(db, user)
    await db.flush()
    return {"id": entity.id, "created_at": entity.created_at, "version": entity.version, "items": list((await db.scalars(select(m.CartItem).where(m.CartItem.cart_id == entity.id).order_by(m.CartItem.created_at, m.CartItem.id))).all())}


async def validate_item(db: AsyncSession, data: s.CartItemIn) -> None:
    product = await get(db, m.Product, data.product_id)
    category = await get(db, m.Category, product.category_id)
    require(product.active and category.active, "PRODUCT_UNAVAILABLE", "Mahsulot faol emas")
    require(data.flavor in product_flavors(product), "INVALID_FLAVOR", "Tanlangan variant mavjud emas")
    variants = (
        await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id))
    ).all()
    require(bool(variants), "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
    variant = next((variant for variant in variants if variant.size == data.size), None)
    require(variant is not None, "INVALID_SIZE", "Hajm mavjud emas")
    assert variant is not None
    require(variant.price > 0, "UNPRICED_PRODUCT", "Narx hali tasdiqlanmagan")
    require(data.temperature in product.temperatures and data.sugar in product.sugar_levels, "INVALID_COMBINATION", "Tanlov noto‘g‘ri")
    for identity in data.option_ids:
        option = await get(db, m.ProductOption, identity)
        require(option.active and (not option.product_ids or product.id in option.product_ids), "INVALID_OPTION", "Qo‘shimcha mavjud emas")


async def reconcile_cart_item(db: AsyncSession, item: m.CartItem) -> None:
    product = await get(db, m.Product, item.product_id)
    variants = (
        await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id))
    ).all()
    changed = False
    if len(variants) == 1 and item.size != variants[0].size:
        item.size = variants[0].size
        changed = True
    if len(product.temperatures) == 1 and item.temperature != product.temperatures[0]:
        item.temperature = product.temperatures[0]
        changed = True
    flavors = product_flavors(product)
    if item.flavor not in flavors:
        item.flavor = flavors[0]
        changed = True
    if len(product.sugar_levels) == 1 and item.sugar != product.sugar_levels[0]:
        item.sugar = product.sugar_levels[0]
        changed = True
    if changed:
        item.version += 1


async def execute(resource: str, action: str, db: AsyncSession, actor: m.User, id: str = "", body: Any = None, **kwargs: Any) -> Any:
    if resource == "cart":
        if action == "get":
            return await cart_out(db, actor)
        entity = await cart(db, actor, True)
        if action == "add":
            await validate_item(db, body)
            count = len((await db.scalars(select(m.CartItem.id).where(m.CartItem.cart_id == entity.id))).all())
            require(count < 50, "CART_LIMIT", "Savatda 50 ta tanlov bo‘lishi mumkin")
            db.add(m.CartItem(cart_id=entity.id, **body.model_dump()))
        else:
            item = await get(db, m.CartItem, id, True)
            require(item.cart_id == entity.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
            version(item, body.version)
            if action == "remove":
                await db.delete(item)
            else:
                await validate_item(db, body)
                for key, value in body.model_dump(exclude={"version"}).items():
                    setattr(item, key, value)
        entity.version += 1
        await db.flush()
        return await cart_out(db, actor)
    if resource == "addresses":
        if action == "list":
            return list((await db.scalars(select(m.Address).where(m.Address.user_id == actor.id).order_by(m.Address.created_at))).all())
        if action == "create":
            count = len((await db.scalars(select(m.Address.id).where(m.Address.user_id == actor.id))).all())
            require(count < 20, "ADDRESS_LIMIT", "Manzillar soni chegaralangan")
            address = m.Address(user_id=actor.id, **body.model_dump())
            db.add(address)
            await db.flush()
            return address
        address = await get(db, m.Address, id, True)
        require(address.user_id == actor.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
        version(address, body.version)
        await db.delete(address)
        return {"ok": True}
    if resource == "favorites":
        if action == "list":
            products = (await db.scalars(select(m.Product).join(m.Favorite, m.Favorite.product_id == m.Product.id).where(m.Favorite.user_id == actor.id, m.Product.active.is_(True)).order_by(m.Product.name))).all()
            return [await catalog.product_out(db, product) for product in products]
        product = await get(db, m.Product, id)
        if action == "add":
            require(product.active, "PRODUCT_UNAVAILABLE", "Mahsulot faol emas")
            await db.execute(insert(m.Favorite).values(user_id=actor.id, product_id=id).on_conflict_do_nothing())
        else:
            await db.execute(delete(m.Favorite).where(m.Favorite.user_id == actor.id, m.Favorite.product_id == id))
        return {"ok": True}
    if resource == "reviews":
        order = await get(db, m.Order, body.order_id)
        require(order.customer_id == actor.id and order.status == "COMPLETED", "REVIEW_UNAVAILABLE", "Faqat yakunlangan buyurtmaga baho bering", 403)
        review = m.Review(user_id=actor.id, **body.model_dump())
        db.add(review)
        await db.flush()
        return review
    if resource == "support":
        support = m.Support(user_id=actor.id, text=body.text, replies=[])
        db.add(support)
        await db.flush()
        for administrator in (await db.scalars(select(m.User).where(m.User.role == "ADMIN", m.User.active.is_(True), m.User.telegram_id.is_not(None)))).all():
            pref = await db.get(m.AdminPreference, administrator.id)
            if pref is None or pref.support:
                await db.execute(insert(m.Notification).values(user_id=administrator.id, required_role="ADMIN", event="SUPPORT", event_key=f"support:{support.id}:{administrator.id}", text="Yangi murojaat. /admin orqali oching.\n"+body.text[:1000]).on_conflict_do_nothing(index_elements=["event_key"]))
        return support
    raise ValueError(resource)


async def repeat(db: AsyncSession, actor: m.User, identity: str) -> dict[str, Any]:
    order = await get(db, m.Order, identity)
    require(order.customer_id == actor.id, "FORBIDDEN", "Ruxsat yo‘q", 403)
    target = await cart(db, actor, True)
    items = (await db.scalars(select(m.OrderItem).where(m.OrderItem.order_id == identity))).all()
    additions = []
    for item in items:
        data = s.CartItemIn(product_id=item.product_id, quantity=item.quantity, size=item.snapshot["size"], flavor=item.snapshot.get("flavor", "Klassik"), temperature=item.snapshot["temperature"], sugar=item.snapshot["sugar"], option_ids=[o["id"] for o in item.snapshot["options"]])
        await validate_item(db, data)
        additions.append(data)
    await db.execute(delete(m.CartItem).where(m.CartItem.cart_id == target.id))
    for data in additions:
        db.add(m.CartItem(cart_id=target.id, **data.model_dump()))
    target.version += 1
    await db.flush()
    return await cart_out(db, actor)
