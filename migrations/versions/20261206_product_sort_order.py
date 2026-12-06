"""Add sort_order to products and backfill packaged menu positions cleanly."""
import sqlalchemy as sa
from alembic import op

revision = "20261206_product_sort_order"
down_revision = "20261205_business_contact"
branch_labels = None
depends_on = None

PACKAGED_PRODUCT_ORDER = (
    "milkshake",
    "chocolate-milkshake",
    "mojito",
    "americano",
    "latte",
    "cappuccino",
    "iced-latte",
    "espresso",
    "medovik",
    "brownie",
    "croissant",
    "pie",
    "baklava",
    "choco-fruit",
    "bardak-tea",
    "lemon-tea",
)


def upgrade() -> None:
    op.add_column("products", sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False))
    op.alter_column("products", "sort_order", server_default=None)
    connection = op.get_bind()
    for order, slug in enumerate(PACKAGED_PRODUCT_ORDER, start=1):
        connection.execute(
            sa.text(
                "UPDATE products SET sort_order = :order "
                "FROM seed_records "
                "WHERE products.id = seed_records.resource_id "
                "AND seed_records.key = :key "
                "AND products.sort_order = 0"
            ),
            {"order": order, "key": f"real:product:{slug}"},
        )


def downgrade() -> None:
    op.drop_column("products", "sort_order")
