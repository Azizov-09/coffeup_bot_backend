import logging
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business import product_flavors
from app.core.config import settings
from app.core.errors import require
from app.db import models as m
from app.modules import files, orders
from app.modules import schemas as s
from app.modules.common import audit, get, paginate, version

MODELS: dict[str, Any] = {"categories": m.Category, "products": m.Product, "options": m.ProductOption, "branches": m.Branch, "promos": m.Promo}
LOG = logging.getLogger(__name__)


def resolve_product_image(product: m.Product) -> Path | None:
    """Resolve product media from storage first, then packaged catalog assets."""
    image_path = product.image_path
    if not image_path:
        return None
    target = files.try_resolve(image_path)
    if target is not None:
        return target
    from app.seeders.real import resolve_packaged_image

    target = resolve_packaged_image(image_path, product.id)
    if target is not None:
        return target
    LOG.warning(
        "Product media unavailable product_id=%s image_path=%r storage_path=%s reason=%s",
        product.id,
        image_path,
        settings().storage_path,
        "packaged_asset_missing"
        if image_path.startswith("catalog-") and image_path.endswith(".webp")
        else "storage_file_missing_or_invalid",
    )
    return None


async def product_out(db: AsyncSession, product: m.Product) -> dict[str, Any]:
    result = {c.name: getattr(product, c.name) for c in m.Product.__table__.columns if c.name != "image_path"}
    result["flavors"] = product_flavors(product)
    result["variants"] = [s.VariantIn.model_validate(v) for v in (await db.scalars(select(m.Variant).where(m.Variant.product_id == product.id).order_by(m.Variant.size))).all()]
    result["image_url"] = f"/api/v1/products/{product.id}/image" if product.image_path else None
    return result


async def validate_relations(db: AsyncSession, resource: str, data: dict[str, Any]) -> None:
    if resource == "products":
        category = await get(db, m.Category, data["category_id"])
        require(category.active, "CATEGORY_ARCHIVED", "Kategoriya faol emas")
    if resource == "options":
        for identity in data.get("product_ids", []):
            await get(db, m.Product, identity)


async def execute(resource: str, action: str, db: AsyncSession, actor: m.User | None = None,
                  id: str = "", body: Any = None, file: UploadFile | None = None, **kwargs: Any) -> Any:
    model = MODELS[resource]
    if action == "list":
        stmt = select(model)
        archived = kwargs.get("status") == "archived"
        if archived:
            require(actor is not None and actor.role == "ADMIN", "FORBIDDEN", "Ruxsat yo‘q", 403)
        stmt = stmt.where(model.active.is_(not archived))
        if kwargs.get("search"):
            field: Any = getattr(model, "name", None) if resource != "promos" else m.Promo.code
            stmt = stmt.where(field.ilike("%" + kwargs["search"] + "%"))
        if resource == "products" and kwargs.get("branch_id"):
            stmt = stmt.where(~m.Product.id.in_(select(m.ProductAvailability.product_id).where(m.ProductAvailability.branch_id == kwargs["branch_id"], m.ProductAvailability.available.is_(False))))
        sort = kwargs.get("sort", "-created_at")
        field = getattr(model, sort.lstrip("-"), model.created_at)
        stmt = stmt.order_by(field.desc() if sort.startswith("-") else field.asc(), model.id)
        result = await paginate(db, stmt, kwargs.get("page", 1), kwargs.get("page_size", 25))
        if resource == "products":
            result["items"] = [await product_out(db, p) for p in result["items"]]
        return result
    if action in {"get", "image_file"}:
        entity = await get(db, model, id)
        require(entity.active or (actor is not None and actor.role == "ADMIN"), "NOT_FOUND", "Ma’lumot topilmadi", 404)
        if action == "image_file":
            require(bool(entity.image_path), "NOT_FOUND", "Rasm mavjud emas", 404)
            target = resolve_product_image(entity) if resource == "products" else files.try_resolve(entity.image_path)
            require(target is not None, "NOT_FOUND", "Fayl topilmadi", 404)
            assert target is not None
            suffix = target.suffix.lower()
            media_type = "image/webp" if suffix == ".webp" else "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
            return FileResponse(target, media_type=media_type)
        return await product_out(db, entity) if resource == "products" else entity
    assert actor is not None
    validated = await files.validate(file, images_only=True) if file else None
    await orders.finance_lock(db)
    if action == "create":
        data = body.model_dump(exclude={"variants"})
        if resource == "branches":
            data["delivery_fee"] = 0
        await validate_relations(db, resource, data)
        entity = model(**data)
        db.add(entity)
        await db.flush()
    else:
        entity = await get(db, model, id, True)
        if action == "availability":
            await get(db, m.Branch, kwargs["branch_id"])
            setting = await db.get(m.ProductAvailability, (id, kwargs["branch_id"]))
            if setting:
                setting.available = body.available
            else:
                db.add(m.ProductAvailability(product_id=id, branch_id=kwargs["branch_id"], available=body.available))
            entity.version += 1
            audit(db, actor, "PRODUCT_AVAILABILITY", entity, branch_id=kwargs["branch_id"], available=body.available)
            return {"ok": True}
        version(entity, body.version if body else kwargs["version"])
        if action == "archive":
            entity.active = False
            if resource == "products":
                entity.menu_visible = False
        elif action == "update":
            data = body.model_dump(exclude={"version", "variants"})
            if resource == "branches":
                data["delivery_fee"] = 0
            if resource == "products":
                for optional_field in ("flavors", "sort_order", "menu_visible", "price_min", "price_max"):
                    if optional_field not in body.model_fields_set:
                        data.pop(optional_field, None)
                if body.variants and "price_min" not in body.model_fields_set and "price_max" not in body.model_fields_set:
                    data["price_min"] = None
                    data["price_max"] = None
            await validate_relations(db, resource, data)
            for key, value in data.items():
                setattr(entity, key, value)
        elif action == "image":
            assert validated is not None
            # Re-encode public images to strip metadata and appended payloads.
            import io

            from PIL import Image
            with Image.open(io.BytesIO(validated[0])) as im:
                output = io.BytesIO()
                im.convert("RGB").save(output, "PNG")
            entity.image_path = files.store(output.getvalue(), "png")[0]
    if resource == "products" and action in {"create", "update"}:
        await db.execute(delete(m.Variant).where(m.Variant.product_id == entity.id))
        for variant in body.variants:
            db.add(m.Variant(product_id=entity.id, **variant.model_dump()))
    audit(db, actor, resource.upper() + "_" + action.upper(), entity)
    await db.flush()
    if action == "archive":
        return {"ok": True}
    return await product_out(db, entity) if resource == "products" else entity


async def nearest(db: AsyncSession, latitude: float, longitude: float) -> list[dict[str, Any]]:
    result = []
    for branch in (await db.scalars(select(m.Branch).where(m.Branch.active.is_(True)))).all():
        km = orders.distance(latitude, longitude, branch.latitude, branch.longitude)
        if orders.branch_open(branch) and km <= branch.delivery_radius_km:
            result.append({"branch": branch, "straight_line_km": round(km, 3), "google_maps_url": f"https://www.google.com/maps/search/?api=1&query={branch.latitude},{branch.longitude}", "yandex_maps_url": f"https://yandex.com/maps/?pt={branch.longitude},{branch.latitude}&z=16"})
    return sorted(result, key=lambda v: v["straight_line_km"])
