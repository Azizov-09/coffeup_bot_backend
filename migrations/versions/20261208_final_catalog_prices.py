"""Apply final confirmed COFFEEUP catalog prices, variants, and temperatures once."""
import json
import uuid
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "20261208_final_catalog_prices"
down_revision = "20261206_menu_visibility_pricing"
branch_labels = None
depends_on = None

SEED_NAMESPACE = uuid.UUID("37ddf6cc-ce83-4488-a371-34bd51b17f62")

CONFIRMED_SPECS: tuple[dict[str, Any], ...] = (
    {
        "slug": "milkshake",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("S", 20000), ("L", 25000)],
        "drop_m": True,
    },
    {
        "slug": "chocolate-milkshake",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("S", 20000), ("L", 25000)],
        "drop_m": True,
    },
    {
        "slug": "mojito",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 25000)],
        "preserve_existing_variants": True,
    },
    {
        "slug": "americano",
        "temperatures": ["HOT", "COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0, 1, 2, 3],
        "variants": [("S", 20000), ("L", 25000)],
        "drop_m": True,
    },
    {
        "slug": "latte",
        "temperatures": ["HOT", "COLD"],
        "flavors": ["Klassik", "Karamel", "Vanil"],
        "sugar_levels": [0, 1, 2, 3],
        "variants": [("S", 20000), ("L", 25000)],
        "drop_m": True,
    },
    {
        "slug": "cappuccino",
        "temperatures": ["HOT", "COLD"],
        "flavors": ["Klassik", "Karamel", "Vanil"],
        "sugar_levels": [0, 1, 2, 3],
        "variants": [("S", 20000), ("L", 25000)],
        "drop_m": True,
    },
    {
        "slug": "iced-latte",
        "temperatures": ["HOT", "COLD"],
        "flavors": ["Klassik", "Karamel", "Vanil"],
        "sugar_levels": [0, 1, 2, 3],
        "variants": [("S", 25000), ("L", 25000)],
        "drop_m": True,
    },
    {
        "slug": "espresso",
        "temperatures": ["HOT", "COLD"],
        "flavors": ["Klassik", "Amerikana"],
        "sugar_levels": [0, 1, 2, 3],
        "variants": [("S", 20000), ("L", 20000)],
        "drop_m": True,
    },
    {
        "slug": "medovik",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 10000)],
    },
    {
        "slug": "brownie",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 10000)],
    },
    {
        "slug": "croissant",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 10000)],
    },
    {
        "slug": "pie",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 10000)],
    },
    {
        "slug": "baklava",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 10000)],
    },
    {
        "slug": "choco-fruit",
        "temperatures": ["COLD"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 30000)],
    },
    {
        "slug": "lemon-tea",
        "temperatures": ["HOT"],
        "flavors": ["Klassik"],
        "sugar_levels": [0],
        "variants": [("M", 15000)],
    },
)


def _seed_uuid(slug: str) -> str:
    return str(uuid.uuid5(SEED_NAMESPACE, f"real:product:{slug}"))


def _find_product_id(connection: sa.Connection, slug: str) -> str | None:
    key = f"real:product:{slug}"
    fallback_id = _seed_uuid(slug)
    return connection.execute(
        sa.text(
            "SELECT p.id FROM products p "
            "LEFT JOIN seed_records s ON s.resource_id = p.id "
            "WHERE s.key = :key OR p.id = :fallback_id "
            "LIMIT 1"
        ),
        {"key": key, "fallback_id": fallback_id},
    ).scalar_one_or_none()


def upgrade() -> None:
    connection = op.get_bind()
    for spec in CONFIRMED_SPECS:
        product_id = _find_product_id(connection, spec["slug"])
        if product_id is None:
            continue

        connection.execute(
            sa.text(
                "UPDATE products SET "
                "temperatures = CAST(:temperatures AS json), "
                "flavors = CAST(:flavors AS json), "
                "sugar_levels = CAST(:sugar_levels AS json), "
                "active = TRUE, "
                "menu_visible = TRUE, "
                "price_min = NULL, "
                "price_max = NULL, "
                "version = version + 1 "
                "WHERE id = :product_id"
            ),
            {
                "product_id": product_id,
                "temperatures": json.dumps(spec["temperatures"]),
                "flavors": json.dumps(spec["flavors"]),
                "sugar_levels": json.dumps(spec["sugar_levels"]),
            },
        )

        if spec.get("drop_m"):
            connection.execute(
                sa.text(
                    "DELETE FROM product_variants WHERE product_id = :product_id AND size = 'M'"
                ),
                {"product_id": product_id},
            )

        skip_variants = False
        if spec.get("preserve_existing_variants"):
            existing_count = connection.execute(
                sa.text("SELECT COUNT(*) FROM product_variants WHERE product_id = :product_id"),
                {"product_id": product_id},
            ).scalar_one()
            skip_variants = existing_count > 0

        if not skip_variants:
            for size, price in spec["variants"]:
                connection.execute(
                    sa.text(
                        "INSERT INTO product_variants (id, created_at, version, product_id, size, price) "
                        "VALUES (:id, NOW(), 1, :product_id, :size, :price) "
                        "ON CONFLICT (product_id, size) DO UPDATE SET "
                        "price = EXCLUDED.price, "
                        "version = product_variants.version + 1"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "product_id": product_id,
                        "size": size,
                        "price": price,
                    },
                )

        connection.execute(
            sa.text(
                "INSERT INTO product_availability (product_id, branch_id, available) "
                "SELECT :product_id, b.id, TRUE FROM branches b WHERE b.active IS TRUE "
                "ON CONFLICT (product_id, branch_id) DO NOTHING"
            ),
            {"product_id": product_id},
        )

    bardak_id = _find_product_id(connection, "bardak-tea")
    if bardak_id is not None:
        connection.execute(
            sa.text(
                "UPDATE products SET "
                "temperatures = CAST(:temperatures AS json), "
                "flavors = CAST(:flavors AS json), "
                "sugar_levels = CAST(:sugar_levels AS json), "
                "price_min = NULL, "
                "price_max = NULL "
                "WHERE id = :product_id "
                "AND active IS FALSE "
                "AND NOT EXISTS (SELECT 1 FROM product_variants v WHERE v.product_id = products.id)"
            ),
            {
                "product_id": bardak_id,
                "temperatures": json.dumps(["HOT"]),
                "flavors": json.dumps(["Klassik"]),
                "sugar_levels": json.dumps([0]),
            },
        )


def downgrade() -> None:
    # Pricing corrections preserve confirmed menu prices without reverting historical snapshots.
    pass
