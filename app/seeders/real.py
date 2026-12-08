"""Explicit, transactional owner-menu import. Prices without a mapping stay unsellable."""
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import delete, select, text

from app.core.config import settings
from app.core.errors import require
from app.db import models as m
from app.db.session import SessionFactory
from app.modules import orders
from app.seeders.base import identity

ROOT = Path(__file__).parent
IMAGES_ROOT = (ROOT / "images").resolve()
MANIFEST = json.loads((ROOT / "real_catalog.json").read_text(encoding="utf-8"))


def catalog_image_name(data: bytes) -> str:
    return "catalog-" + hashlib.sha256(data).hexdigest()[:40] + ".webp"


def _build_packaged_maps() -> tuple[dict[str, Path], dict[str, Path]]:
    by_name: dict[str, Path] = {}
    by_product_id: dict[str, Path] = {}
    for entry in MANIFEST["products"]:
        filename = entry.get("image_filename")
        if not filename or Path(filename).name != filename:
            continue
        path = (IMAGES_ROOT / filename).resolve()
        if path.parent != IMAGES_ROOT or not path.is_file():
            continue
        by_name[catalog_image_name(path.read_bytes())] = path
        by_product_id[identity("real:product:" + entry["slug"])] = path
    return by_name, by_product_id


_PACKAGED_BY_NAME, _PACKAGED_BY_PRODUCT_ID = _build_packaged_maps()


def resolve_packaged_image(image_path: str | None, product_id: str | None = None) -> Path | None:
    if not image_path or Path(image_path).name != image_path:
        return None
    if not (image_path.startswith("catalog-") and image_path.endswith(".webp")):
        return None
    candidate = _PACKAGED_BY_NAME.get(image_path)
    if candidate is None and product_id:
        candidate = _PACKAGED_BY_PRODUCT_ID.get(product_id)
    if candidate is None:
        return None
    resolved = candidate.resolve()
    return resolved if resolved.parent == IMAGES_ROOT and resolved.is_file() else None


def image_bytes(filename: str) -> bytes | None:
    path = ROOT / "images" / filename
    require(path.parent == ROOT / "images", "INVALID_IMAGE_PATH", "Rasm manzili noto‘g‘ri")
    if not path.is_file():
        return None
    require(path.stat().st_size <= 8*1024*1024, "IMAGE_TOO_LARGE", "Rasm juda katta")
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        require(image.format == "WEBP" and image.width <= 2000 and image.height <= 2000, "INVALID_IMAGE", "WebP rasmni tekshiring")
        image.verify()
    return data


async def run(*, dry_run=False, update=False, archive_demo=False, allow_production=False, factory: Any = SessionFactory):
    require(settings().environment != "production" or allow_production, "PRODUCTION_SEED_DISABLED", "Production uchun --allow-production talab qilinadi")
    require(not archive_demo or settings().environment != "production", "PRODUCTION_CLEANUP_DISABLED", "Production demo tozalash avtomatik bajarilmaydi")
    report: dict[str, Any] = {"categories_created": 0, "products_created": 0, "products_updated": 0, "products_skipped": 0, "active_products": 0, "draft_products": 0, "archived_demo": 0, "images_restored": 0, "images_available": [], "images_missing": [], "price_confirmation_required": [], "dry_run": dry_run}
    async with factory() as db:
        async with db.begin():
            await orders.finance_lock(db)
            await db.execute(text("SELECT pg_advisory_xact_lock(76002001)"))
            categories = {}
            for entry in MANIFEST['categories']:
                key = "real:category:"+entry['slug']
                entity = await db.get(m.Category, identity(key))
                if entity is None:
                    entity = m.Category(id=identity(key), name=entry['name'], sort_order=entry['sort_order'])
                    db.add_all([entity, m.SeedRecord(key=key, resource_id=entity.id)])
                    report['categories_created'] += 1
                elif update:
                    entity.name, entity.sort_order = entry['name'], entry['sort_order']
                    entity.version += 1
                categories[entry['slug']] = entity
            await db.flush()
            branches = list((await db.scalars(select(m.Branch).where(m.Branch.active.is_(True)))).all())
            for index, entry in enumerate(MANIFEST['products'], start=1):
                key = "real:product:"+entry['slug']
                product = await db.get(m.Product, identity(key))
                confirmed = entry['pricing_status'] == 'CONFIRMED'
                sort_order = int(entry.get('sort_order', index))
                candidates = entry.get('menu_price_candidates') or []
                price_min = min(candidates) if not confirmed and len(candidates) >= 2 else None
                price_max = max(candidates) if not confirmed and len(candidates) >= 2 else None
                data = image_bytes(entry['image_filename'])
                report['images_available' if data else 'images_missing'].append(entry['slug'])
                if not confirmed:
                    report['price_confirmation_required'].append(entry['slug'])
                if product is not None and not update:
                    if product.sort_order == 0:
                        product.sort_order = sort_order
                    if not product.active and product.price_min is None and price_min is not None:
                        if await db.scalar(select(m.Variant.id).where(m.Variant.product_id == product.id)) is None:
                            product.price_min, product.price_max = price_min, price_max
                    report['products_skipped'] += 1
                else:
                    default_sugar = [0, 1, 2, 3] if entry['category'] in {'hot-coffee', 'cold-coffee'} else [0]
                    values = {"name": entry['name'], "description": entry['description'], "category_id": categories[entry['category']].id, "sort_order": sort_order, "menu_visible": True, "price_min": price_min, "price_max": price_max, "temperatures": entry.get('temperature', ['COLD']), "flavors": entry.get('flavors', ['Klassik']), "sugar_levels": entry.get('sugar_levels', default_sugar), "active": confirmed}
                    if product is None:
                        product = m.Product(id=identity(key), **values)
                        db.add_all([product, m.SeedRecord(key=key, resource_id=product.id)])
                        report['products_created'] += 1
                    else:
                        for field, value in values.items():
                            setattr(product, field, value)
                        product.version += 1
                        report['products_updated'] += 1
                    await db.flush()
                    await db.execute(delete(m.Variant).where(m.Variant.product_id == product.id))
                    if confirmed:
                        if entry.get("variants"):
                            for variant_spec in entry["variants"]:
                                db.add(
                                    m.Variant(
                                        product_id=product.id,
                                        size=variant_spec["size"],
                                        price=variant_spec["price"],
                                    )
                                )
                        elif entry.get("price"):
                            # Single confirmed fixed price uses the M transport key without inferring additional sizes.
                            db.add(m.Variant(product_id=product.id, size="M", price=entry["price"]))
                    for branch in branches:
                        if not await db.get(m.ProductAvailability, (product.id, branch.id)):
                            db.add(m.ProductAvailability(product_id=product.id, branch_id=branch.id))
                assert product is not None
                if data:
                    # Content-addressed names are stable; restore missing packaged assets
                    # into persistent storage without overwriting custom admin uploads.
                    name = catalog_image_name(data)
                    is_packaged_slot = not product.image_path or (
                        product.image_path.startswith("catalog-") and product.image_path.endswith(".webp")
                    )
                    if is_packaged_slot or update:
                        if not dry_run:
                            root = settings().storage_path
                            root.mkdir(parents=True, exist_ok=True)
                            target = root / name
                            if not target.is_file():
                                try:
                                    with target.open("xb") as handle:
                                        handle.write(data)
                                    if product.image_path:
                                        report["images_restored"] += 1
                                except FileExistsError:
                                    pass
                        if not product.image_path or update or product.image_path != name:
                            product.image_path = name
                report['active_products' if product.active else 'draft_products'] += 1
            if archive_demo:
                real_ids = set((await db.scalars(select(m.SeedRecord.resource_id).where(m.SeedRecord.key.like('real:%')))).all())
                for slug in ('americano', 'cappuccino', 'latte', 'mocha', 'ice-latte'):
                    key = 'product:'+slug
                    record = await db.get(m.SeedRecord, key)
                    if record and record.resource_id not in real_ids:
                        product = await db.get(m.Product, record.resource_id)
                        if product and product.active:
                            product.active = False
                            product.menu_visible = False
                            product.version += 1
                            report['archived_demo'] += 1
                # Legacy paid add-ons are development records, not owner-menu flavors.
                for slug in ('vanilla', 'caramel', 'espresso'):
                    record = await db.get(m.SeedRecord, 'option:'+slug)
                    if record and record.resource_id not in real_ids:
                        option = await db.get(m.ProductOption, record.resource_id)
                        if option and option.active:
                            option.active = False
                            option.version += 1
            await db.flush()
            if dry_run:
                await db.rollback()
    return report
