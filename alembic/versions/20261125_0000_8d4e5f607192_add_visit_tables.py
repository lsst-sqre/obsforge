"""Add visit and visitdetector tables.

Revision ID: 8d4e5f607192
Revises: 7c3d4e5f6081
Create Date: 2026-11-25 00:00:00.000000+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8d4e5f607192"
down_revision: str | None = "7c3d4e5f6081"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "visit",
        sa.Column("instrument", sa.Text(), nullable=False),
        sa.Column(
            "visitid", sa.BigInteger(), autoincrement=False, nullable=False
        ),
        sa.Column("visit", sa.BigInteger(), nullable=False),
        sa.Column("physical_filter", sa.String(length=4), nullable=True),
        sa.Column("band", sa.String(length=1), nullable=True),
        sa.Column("ra", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("dec", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("decl", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("skyrotation", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("azimuth", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("altitude", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("zenithdistance", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("airmass", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("exptime", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("expmidpt", sa.DateTime(), nullable=True),
        sa.Column("expmidptmjd", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("obsstart", sa.DateTime(), nullable=True),
        sa.Column("obsstartmjd", sa.DOUBLE_PRECISION(), nullable=True),
        sa.PrimaryKeyConstraint("instrument", "visitid"),
        sa.UniqueConstraint(
            "instrument", "visit", name="visit_instrument_visit_key"
        ),
    )
    op.create_table(
        "visitdetector",
        sa.Column("instrument", sa.Text(), nullable=False),
        sa.Column(
            "detectorid", sa.BigInteger(), autoincrement=False, nullable=False
        ),
        sa.Column(
            "visitid", sa.BigInteger(), autoincrement=False, nullable=False
        ),
        sa.Column("physical_filter", sa.String(length=32), nullable=True),
        sa.Column("band", sa.String(length=32), nullable=True),
        sa.Column("ra", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("dec", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("pixelscale", sa.REAL(), nullable=True),
        sa.Column("zenithdistance", sa.REAL(), nullable=True),
        sa.Column("exptime", sa.REAL(), nullable=True),
        sa.Column("zeropoint", sa.REAL(), nullable=True),
        sa.Column("psfsigma", sa.REAL(), nullable=True),
        sa.Column("psfarea", sa.REAL(), nullable=True),
        sa.Column("psfixx", sa.REAL(), nullable=True),
        sa.Column("psfiyy", sa.REAL(), nullable=True),
        sa.Column("psfixy", sa.REAL(), nullable=True),
        sa.Column("skybg", sa.REAL(), nullable=True),
        sa.Column("skynoise", sa.REAL(), nullable=True),
        sa.Column("psfadaptivethresholdvalue", sa.REAL(), nullable=True),
        sa.Column(
            "psfadaptiveincludethresholdmultiplier",
            sa.REAL(),
            nullable=True,
        ),
        sa.Column("nshapeletsstar", sa.Integer(), nullable=True),
        sa.Column("shapeletsonlyiqscore", sa.REAL(), nullable=True),
        sa.Column("shapeletsiqscore", sa.REAL(), nullable=True),
        sa.Column(
            "centroiddiffshapeletsvsslotmedian", sa.REAL(), nullable=True
        ),
        sa.Column("shapeletsstaremedian", sa.REAL(), nullable=True),
        sa.Column(
            "shapeletsstarunnormalizedemedian", sa.REAL(), nullable=True
        ),
        sa.Column("refcatsourcedensity", sa.REAL(), nullable=True),
        sa.Column("astromoffsetmean", sa.REAL(), nullable=True),
        sa.Column("astromoffsetstd", sa.REAL(), nullable=True),
        sa.Column("npsfstar", sa.Integer(), nullable=True),
        sa.Column("psfstardeltae1median", sa.REAL(), nullable=True),
        sa.Column("psfstardeltae2median", sa.REAL(), nullable=True),
        sa.Column("psfstardeltae1scatter", sa.REAL(), nullable=True),
        sa.Column("psfstardeltae2scatter", sa.REAL(), nullable=True),
        sa.Column("psfstardeltasizemedian", sa.REAL(), nullable=True),
        sa.Column("psfstardeltasizescatter", sa.REAL(), nullable=True),
        sa.Column("psfstarscaleddeltasizescatter", sa.REAL(), nullable=True),
        sa.Column("psftraceradiusdelta", sa.REAL(), nullable=True),
        sa.Column("psfapfluxdelta", sa.REAL(), nullable=True),
        sa.Column("psfapcorrsigmascaleddelta", sa.REAL(), nullable=True),
        sa.Column("maxdisttonearestpsf", sa.REAL(), nullable=True),
        sa.Column("staremedian", sa.REAL(), nullable=True),
        sa.Column("starunnormalizedemedian", sa.REAL(), nullable=True),
        sa.Column("starcoma1median", sa.REAL(), nullable=True),
        sa.Column("starcoma2median", sa.REAL(), nullable=True),
        sa.Column("startrefoil1median", sa.REAL(), nullable=True),
        sa.Column("startrefoil2median", sa.REAL(), nullable=True),
        sa.Column("starkurtosismedian", sa.REAL(), nullable=True),
        sa.Column("stare41median", sa.REAL(), nullable=True),
        sa.Column("stare42median", sa.REAL(), nullable=True),
        sa.Column("efftime", sa.REAL(), nullable=True),
        sa.Column("efftimepsfsigmascale", sa.REAL(), nullable=True),
        sa.Column("efftimeskybgscale", sa.REAL(), nullable=True),
        sa.Column("efftimezeropointscale", sa.REAL(), nullable=True),
        sa.Column("maglim", sa.REAL(), nullable=True),
        sa.Column("decl", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("ccdvisitid", sa.BigInteger(), nullable=True),
        sa.Column("detector", sa.BigInteger(), nullable=False),
        sa.Column("seeing", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("skyrotation", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("expmidpt", sa.DateTime(), nullable=True),
        sa.Column("expmidptmjd", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("obsstart", sa.DateTime(), nullable=True),
        sa.Column("obsstartmjd", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("darktime", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("xsize", sa.Integer(), nullable=True),
        sa.Column("ysize", sa.Integer(), nullable=True),
        sa.Column("llcra", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("llcdec", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("ulcra", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("ulcdec", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("urcra", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("urcdec", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("lrcra", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("lrcdec", sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column(
            "wcspreliminarydetectorpointingresidual",
            sa.DOUBLE_PRECISION(),
            nullable=True,
        ),
        sa.Column(
            "wcspreliminaryvisitpointingresidual",
            sa.DOUBLE_PRECISION(),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ["instrument", "visitid"], ["visit.instrument", "visit.visitid"]
        ),
        sa.PrimaryKeyConstraint("instrument", "visitid", "detectorid"),
    )


def downgrade() -> None:
    op.drop_table("visitdetector")
    op.drop_table("visit")
