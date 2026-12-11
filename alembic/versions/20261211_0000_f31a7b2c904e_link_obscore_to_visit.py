"""Link ObsCore observations to visits.

Revision ID: f31a7b2c904e
Revises: 8d4e5f607192
Create Date: 2026-12-11 00:00:00.000000+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f31a7b2c904e"
down_revision: str | None = "8d4e5f607192"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "obscore",
        sa.Column("instrument", sa.Text(), nullable=True),
        schema="ivoa",
    )
    op.add_column(
        "obscore",
        sa.Column("visitid", sa.BigInteger(), nullable=True),
        schema="ivoa",
    )
    op.create_foreign_key(
        "obscore_visit_fkey",
        "obscore",
        "visit",
        ["instrument", "visitid"],
        ["instrument", "visitid"],
        source_schema="ivoa",
        match="FULL",
    )
    op.create_index(
        "obscore_instrument_visitid_idx",
        "obscore",
        ["instrument", "visitid"],
        schema="ivoa",
    )


def downgrade() -> None:
    op.drop_index(
        "obscore_instrument_visitid_idx", table_name="obscore", schema="ivoa"
    )
    op.drop_constraint(
        "obscore_visit_fkey", "obscore", type_="foreignkey", schema="ivoa"
    )
    op.drop_column("obscore", "visitid", schema="ivoa")
    op.drop_column("obscore", "instrument", schema="ivoa")
