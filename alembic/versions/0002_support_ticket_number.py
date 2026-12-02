"""support_tickets.ticket_number — the column the API has always written

The baseline creates tables from the *current* ORM metadata, so a fresh
database already has ticket_number while an older dev database does not. Both
paths must work, hence the inspector guard.

Revision ID: 0002_support_ticket_number
Revises: 0001_baseline
Create Date: 2026-12-02
"""
import sqlalchemy as sa
from alembic import op

revision = "0002_support_ticket_number"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("support_tickets")}
    indexes = {i["name"] for i in inspector.get_indexes("support_tickets")}

    if "ticket_number" not in columns:
        op.add_column(
            "support_tickets",
            sa.Column("ticket_number", sa.String(length=32), nullable=False, server_default=""),
        )
    if "ix_support_tickets_ticket_number" not in indexes:
        op.create_index(
            "ix_support_tickets_ticket_number",
            "support_tickets",
            ["ticket_number"],
            unique=True,
        )

    # Existing rows get the same TK00001 format the API hands out.
    rows = bind.execute(
        sa.text("SELECT id FROM support_tickets WHERE ticket_number IS NULL OR ticket_number = ''")
    ).fetchall()
    for (ticket_id,) in rows:
        bind.execute(
            sa.text("UPDATE support_tickets SET ticket_number = :num WHERE id = :id"),
            {"num": f"TK{ticket_id:05d}", "id": ticket_id},
        )


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {i["name"] for i in sa.inspect(bind).get_indexes("support_tickets")}
    if "ix_support_tickets_ticket_number" in indexes:
        op.drop_index("ix_support_tickets_ticket_number", table_name="support_tickets")
    columns = {c["name"] for c in sa.inspect(bind).get_columns("support_tickets")}
    if "ticket_number" in columns:
        op.drop_column("support_tickets", "ticket_number")
