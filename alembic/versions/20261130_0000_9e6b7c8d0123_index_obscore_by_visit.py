"""Index ObsCore rows by instrument and visit.

Revision ID: 9e6b7c8d0123
Revises: 8d4e5f607192
Create Date: 2026-11-30 00:00:00.000000+00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "9e6b7c8d0123"
down_revision: str | None = "8d4e5f607192"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "obscore_by_instrument_visit",
            "obscore",
            ["instrument_name", "lsst_visit"],
            schema="ivoa",
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "obscore_by_instrument_visit",
            table_name="obscore",
            schema="ivoa",
            postgresql_concurrently=True,
        )
