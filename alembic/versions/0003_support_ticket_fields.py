"""support_tickets: branch, priority, assignee, internal notes

Old development databases were created before these fields existed, so every
ticket read failed on the first missing column (`branch_id`). Add whatever is
absent, backfill the branch from the linked order, and leave fresh databases
untouched.

Revision ID: 0003_support_ticket_fields
Revises: 0002_support_ticket_number
Create Date: 2026-12-02
"""
import sqlalchemy as sa
from alembic import op

revision = "0003_support_ticket_fields"
down_revision = "0002_support_ticket_number"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("support_tickets")}
    indexes = {i["name"] for i in inspector.get_indexes("support_tickets")}

    if "branch_id" not in columns:
        op.add_column("support_tickets", sa.Column("branch_id", sa.Integer(), nullable=True))
    if "priority" not in columns:
        op.add_column(
            "support_tickets",
            sa.Column("priority", sa.String(length=16), nullable=False, server_default="medium"),
        )
    if "assigned_staff_id" not in columns:
        op.add_column("support_tickets", sa.Column("assigned_staff_id", sa.Integer(), nullable=True))
    if "internal_notes" not in columns:
        op.add_column("support_tickets", sa.Column("internal_notes", sa.Text(), nullable=True))

    if "ix_support_tickets_branch_id" not in indexes:
        op.create_index("ix_support_tickets_branch_id", "support_tickets", ["branch_id"])
    if "ix_support_tickets_assigned_staff_id" not in indexes:
        op.create_index(
            "ix_support_tickets_assigned_staff_id", "support_tickets", ["assigned_staff_id"]
        )
    if "ix_support_tickets_state" not in indexes:
        op.create_index("ix_support_tickets_state", "support_tickets", ["state"])

    # Old tickets do not know their branch; their order does.
    bind.execute(sa.text(
        "UPDATE support_tickets SET branch_id = ("
        " SELECT orders.branch_id FROM orders WHERE orders.id = support_tickets.order_id"
        ") WHERE branch_id IS NULL AND order_id IS NOT NULL"
    ))


def downgrade() -> None:
    for name in ("ix_support_tickets_state", "ix_support_tickets_assigned_staff_id",
                 "ix_support_tickets_branch_id"):
        indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("support_tickets")}
        if name in indexes:
            op.drop_index(name, table_name="support_tickets")
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("support_tickets")}
    for name in ("internal_notes", "assigned_staff_id", "priority", "branch_id"):
        if name in columns:
            op.drop_column("support_tickets", name)
