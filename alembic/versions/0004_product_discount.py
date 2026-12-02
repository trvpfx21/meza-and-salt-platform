"""product discounts: percent off and an optional end date

Revision ID: 0004_product_discount
Revises: 0003_support_ticket_fields
Create Date: 2026-12-03
"""
import sqlalchemy as sa
from alembic import op

revision = "0004_product_discount"
down_revision = "0003_support_ticket_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("products")}
    if "discount_percent" not in columns:
        op.add_column(
            "products",
            sa.Column("discount_percent", sa.Integer(), nullable=False, server_default="0"),
        )
    if "discount_ends_at" not in columns:
        op.add_column("products", sa.Column("discount_ends_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("products")}
    if "discount_ends_at" in columns:
        op.drop_column("products", "discount_ends_at")
    if "discount_percent" in columns:
        op.drop_column("products", "discount_percent")
