"""Order fee snapshots, catalog selections and secure Telegram administration."""
import sqlalchemy as sa
from alembic import op

revision = "20261202_catalog_admin"
down_revision = "20261201_seeders"
branch_labels = None
depends_on = None


def replace_check(table, marker, expression):
    for constraint in sa.inspect(op.get_bind()).get_check_constraints(table):
        if marker in constraint["sqltext"]:
            op.drop_constraint(constraint["name"], table, type_="check")
    op.create_check_constraint(None, table, expression)


def upgrade():
    op.add_column("orders", sa.Column("order_surcharge", sa.Integer(), server_default="0", nullable=False))
    replace_check("orders", "total =", "order_surcharge >= 0 AND total = subtotal + order_surcharge + delivery_fee - discount - bonus_spent")
    op.add_column("products", sa.Column("flavors", sa.JSON(), server_default='["Klassik"]', nullable=False))
    op.alter_column("products", "flavors", server_default=None)
    op.add_column("cart_items", sa.Column("flavor", sa.String(80), server_default="Klassik", nullable=False))
    op.add_column("notifications", sa.Column("order_id", sa.String(36), sa.ForeignKey("orders.id"), nullable=True))
    op.add_column("notifications", sa.Column("telegram_message_id", sa.Integer(), nullable=True))
    op.add_column("notifications", sa.Column("required_role", sa.String(16), nullable=True))
    op.create_table("admin_telegram_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("token_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Boolean(), nullable=False))
    op.create_index("ix_admin_telegram_links_user_id", "admin_telegram_links", ["user_id"])
    op.create_table("admin_telegram_preferences",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), primary_key=True),
        *(sa.Column(name, sa.Boolean(), nullable=False) for name in ("new_orders", "receipts", "support", "completed")))


def downgrade():
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM orders WHERE order_surcharge <> 0) THEN RAISE EXCEPTION 'New financial snapshots and unit variants prevent downgrade'; END IF; END $$")
    op.drop_table("admin_telegram_preferences")
    op.drop_table("admin_telegram_links")
    op.drop_column("notifications", "order_id")
    op.drop_column("notifications", "telegram_message_id")
    op.drop_column("notifications", "required_role")
    op.drop_column("cart_items", "flavor")
    op.drop_column("products", "flavors")
    replace_check("orders", "total =", "total = subtotal + delivery_fee - discount - bonus_spent")
    op.drop_column("orders", "order_surcharge")
