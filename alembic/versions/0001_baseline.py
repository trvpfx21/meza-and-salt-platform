"""baseline schema — every table from docs/05

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-03

NOTE: this baseline creates the schema directly from the ORM metadata
(Base.metadata.create_all) so it is guaranteed to match app/models and runs
identically on PostgreSQL (production) and SQLite (local tests). Future
changes MUST be hand-written incremental revisions — never edit this file.
"""
from alembic import op

from app.db import Base
from app import models  # noqa: F401  (register tables)

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
