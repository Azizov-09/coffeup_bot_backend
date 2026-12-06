"""Separate menu visibility from orderability and store unconfirmed menu price ranges."""
import sqlalchemy as sa
from alembic import op

revision = "20261206_menu_visibility_pricing"
down_revision = "20261206_product_sort_order"
branch_labels = None
depends_on = None

RANGE_PRICES: dict[str, tuple[int, int]] = {
    "real:product:milkshake": (20000, 25000),
    "real:product:chocolate-milkshake": (20000, 25000),
    "real:product:americano": (20000, 25000),
    "real:product:latte": (20000, 25000),
    "real:product:cappuccino": (20000, 25000),
    "real:product:medovik": (10000, 15000),
    "real:product:brownie": (10000, 15000),
    "real:product:croissant": (10000, 15000),
    "real:product:pie": (10000, 15000),
    "real:product:baklava": (10000, 15000),
}


def upgrade() -> None:
    op.add_column("products", sa.Column("menu_visible", sa.Boolean(), server_default="false", nullable=False))
    op.add_column("products", sa.Column("price_min", sa.Integer(), nullable=True))
    op.add_column("products", sa.Column("price_max", sa.Integer(), nullable=True))
    op.alter_column("products", "menu_visible", server_default=None)

    connection = op.get_bind()
    connection.execute(
        sa.text(
            "UPDATE products SET menu_visible = TRUE "
            "WHERE active IS TRUE OR id IN (SELECT resource_id FROM seed_records WHERE key LIKE 'real:product:%')"
        )
    )
    for key, (low, high) in RANGE_PRICES.items():
        connection.execute(
            sa.text(
                "UPDATE products SET price_min = :low, price_max = :high "
                "FROM seed_records "
                "WHERE products.id = seed_records.resource_id "
                "AND seed_records.key = :key "
                "AND products.active IS FALSE "
                "AND products.price_min IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM product_variants v WHERE v.product_id = products.id)"
            ),
            {"low": low, "high": high, "key": key},
        )


def downgrade() -> None:
    op.drop_column("products", "price_max")
    op.drop_column("products", "price_min")
    op.drop_column("products", "menu_visible")
