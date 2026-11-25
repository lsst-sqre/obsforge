"""SQLAlchemy schemas for visit metadata tables."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION, REAL
from sqlalchemy.orm import Mapped, mapped_column

from .base import SchemaBase

__all__ = ["Visit", "VisitDetector"]


class Visit(SchemaBase):
    """Metadata about one telescope visit."""

    __tablename__ = "visit"

    instrument: Mapped[str] = mapped_column("instrument", Text, nullable=False)
    visitId: Mapped[int] = mapped_column(
        "visitid", BigInteger, autoincrement=False, nullable=False
    )
    visit: Mapped[int] = mapped_column("visit", BigInteger, nullable=False)
    physical_filter: Mapped[str | None] = mapped_column(
        "physical_filter", String(4), nullable=True
    )
    band: Mapped[str | None] = mapped_column("band", String(1), nullable=True)
    ra: Mapped[float | None] = mapped_column(
        "ra", DOUBLE_PRECISION, nullable=True
    )
    dec: Mapped[float | None] = mapped_column(
        "dec", DOUBLE_PRECISION, nullable=True
    )
    decl: Mapped[float | None] = mapped_column(
        "decl", DOUBLE_PRECISION, nullable=True
    )
    skyRotation: Mapped[float | None] = mapped_column(
        "skyrotation", DOUBLE_PRECISION, nullable=True
    )
    azimuth: Mapped[float | None] = mapped_column(
        "azimuth", DOUBLE_PRECISION, nullable=True
    )
    altitude: Mapped[float | None] = mapped_column(
        "altitude", DOUBLE_PRECISION, nullable=True
    )
    zenithDistance: Mapped[float | None] = mapped_column(
        "zenithdistance", DOUBLE_PRECISION, nullable=True
    )
    airmass: Mapped[float | None] = mapped_column(
        "airmass", DOUBLE_PRECISION, nullable=True
    )
    expTime: Mapped[float | None] = mapped_column(
        "exptime", DOUBLE_PRECISION, nullable=True
    )
    expMidpt: Mapped[datetime | None] = mapped_column(
        "expmidpt", DateTime(timezone=False), nullable=True
    )
    expMidptMJD: Mapped[float | None] = mapped_column(
        "expmidptmjd", DOUBLE_PRECISION, nullable=True
    )
    obsStart: Mapped[datetime | None] = mapped_column(
        "obsstart", DateTime(timezone=False), nullable=True
    )
    obsStartMJD: Mapped[float | None] = mapped_column(
        "obsstartmjd", DOUBLE_PRECISION, nullable=True
    )

    __table_args__ = (
        PrimaryKeyConstraint("instrument", "visitid"),
        UniqueConstraint(
            "instrument", "visit", name="visit_instrument_visit_key"
        ),
    )


class VisitDetector(SchemaBase):
    """Per-detector metadata and metrics for one visit."""

    __tablename__ = "visitdetector"
    __table_args__ = (
        PrimaryKeyConstraint("instrument", "visitid", "detectorid"),
        ForeignKeyConstraint(
            ["instrument", "visitid"], ["visit.instrument", "visit.visitid"]
        ),
    )

    instrument: Mapped[str] = mapped_column("instrument", Text, nullable=False)
    detectorId: Mapped[int] = mapped_column(
        "detectorid", BigInteger, autoincrement=False, nullable=False
    )
    visitId: Mapped[int] = mapped_column(
        "visitid",
        BigInteger,
        autoincrement=False,
        nullable=False,
    )
    physical_filter: Mapped[str | None] = mapped_column(
        "physical_filter", String(32), nullable=True
    )
    band: Mapped[str | None] = mapped_column("band", String(32), nullable=True)
    ra: Mapped[float | None] = mapped_column(
        "ra", DOUBLE_PRECISION, nullable=True
    )
    dec: Mapped[float | None] = mapped_column(
        "dec", DOUBLE_PRECISION, nullable=True
    )
    pixelScale: Mapped[float | None] = mapped_column(
        "pixelscale", REAL, nullable=True
    )
    zenithDistance: Mapped[float | None] = mapped_column(
        "zenithdistance", REAL, nullable=True
    )
    expTime: Mapped[float | None] = mapped_column(
        "exptime", REAL, nullable=True
    )
    zeroPoint: Mapped[float | None] = mapped_column(
        "zeropoint", REAL, nullable=True
    )
    psfSigma: Mapped[float | None] = mapped_column(
        "psfsigma", REAL, nullable=True
    )
    psfArea: Mapped[float | None] = mapped_column(
        "psfarea", REAL, nullable=True
    )
    psfIxx: Mapped[float | None] = mapped_column("psfixx", REAL, nullable=True)
    psfIyy: Mapped[float | None] = mapped_column("psfiyy", REAL, nullable=True)
    psfIxy: Mapped[float | None] = mapped_column("psfixy", REAL, nullable=True)
    skyBg: Mapped[float | None] = mapped_column("skybg", REAL, nullable=True)
    skyNoise: Mapped[float | None] = mapped_column(
        "skynoise", REAL, nullable=True
    )
    psfAdaptiveThresholdValue: Mapped[float | None] = mapped_column(
        "psfadaptivethresholdvalue", REAL, nullable=True
    )
    psfAdaptiveIncludeThresholdMultiplier: Mapped[float | None] = (
        mapped_column(
            "psfadaptiveincludethresholdmultiplier", REAL, nullable=True
        )
    )
    nShapeletsStar: Mapped[int | None] = mapped_column(
        "nshapeletsstar", Integer, nullable=True
    )
    shapeletsOnlyIqScore: Mapped[float | None] = mapped_column(
        "shapeletsonlyiqscore", REAL, nullable=True
    )
    shapeletsIqScore: Mapped[float | None] = mapped_column(
        "shapeletsiqscore", REAL, nullable=True
    )
    centroidDiffShapeletsVsSlotMedian: Mapped[float | None] = mapped_column(
        "centroiddiffshapeletsvsslotmedian", REAL, nullable=True
    )
    shapeletsStarEMedian: Mapped[float | None] = mapped_column(
        "shapeletsstaremedian", REAL, nullable=True
    )
    shapeletsStarUnNormalizedEMedian: Mapped[float | None] = mapped_column(
        "shapeletsstarunnormalizedemedian", REAL, nullable=True
    )
    refCatSourceDensity: Mapped[float | None] = mapped_column(
        "refcatsourcedensity", REAL, nullable=True
    )
    astromOffsetMean: Mapped[float | None] = mapped_column(
        "astromoffsetmean", REAL, nullable=True
    )
    astromOffsetStd: Mapped[float | None] = mapped_column(
        "astromoffsetstd", REAL, nullable=True
    )
    nPsfStar: Mapped[int | None] = mapped_column(
        "npsfstar", Integer, nullable=True
    )
    psfStarDeltaE1Median: Mapped[float | None] = mapped_column(
        "psfstardeltae1median", REAL, nullable=True
    )
    psfStarDeltaE2Median: Mapped[float | None] = mapped_column(
        "psfstardeltae2median", REAL, nullable=True
    )
    psfStarDeltaE1Scatter: Mapped[float | None] = mapped_column(
        "psfstardeltae1scatter", REAL, nullable=True
    )
    psfStarDeltaE2Scatter: Mapped[float | None] = mapped_column(
        "psfstardeltae2scatter", REAL, nullable=True
    )
    psfStarDeltaSizeMedian: Mapped[float | None] = mapped_column(
        "psfstardeltasizemedian", REAL, nullable=True
    )
    psfStarDeltaSizeScatter: Mapped[float | None] = mapped_column(
        "psfstardeltasizescatter", REAL, nullable=True
    )
    psfStarScaledDeltaSizeScatter: Mapped[float | None] = mapped_column(
        "psfstarscaleddeltasizescatter", REAL, nullable=True
    )
    psfTraceRadiusDelta: Mapped[float | None] = mapped_column(
        "psftraceradiusdelta", REAL, nullable=True
    )
    psfApFluxDelta: Mapped[float | None] = mapped_column(
        "psfapfluxdelta", REAL, nullable=True
    )
    psfApCorrSigmaScaledDelta: Mapped[float | None] = mapped_column(
        "psfapcorrsigmascaleddelta", REAL, nullable=True
    )
    maxDistToNearestPsf: Mapped[float | None] = mapped_column(
        "maxdisttonearestpsf", REAL, nullable=True
    )
    starEMedian: Mapped[float | None] = mapped_column(
        "staremedian", REAL, nullable=True
    )
    starUnNormalizedEMedian: Mapped[float | None] = mapped_column(
        "starunnormalizedemedian", REAL, nullable=True
    )
    starComa1Median: Mapped[float | None] = mapped_column(
        "starcoma1median", REAL, nullable=True
    )
    starComa2Median: Mapped[float | None] = mapped_column(
        "starcoma2median", REAL, nullable=True
    )
    starTrefoil1Median: Mapped[float | None] = mapped_column(
        "startrefoil1median", REAL, nullable=True
    )
    starTrefoil2Median: Mapped[float | None] = mapped_column(
        "startrefoil2median", REAL, nullable=True
    )
    starKurtosisMedian: Mapped[float | None] = mapped_column(
        "starkurtosismedian", REAL, nullable=True
    )
    starE41Median: Mapped[float | None] = mapped_column(
        "stare41median", REAL, nullable=True
    )
    starE42Median: Mapped[float | None] = mapped_column(
        "stare42median", REAL, nullable=True
    )
    effTime: Mapped[float | None] = mapped_column(
        "efftime", REAL, nullable=True
    )
    effTimePsfSigmaScale: Mapped[float | None] = mapped_column(
        "efftimepsfsigmascale", REAL, nullable=True
    )
    effTimeSkyBgScale: Mapped[float | None] = mapped_column(
        "efftimeskybgscale", REAL, nullable=True
    )
    effTimeZeroPointScale: Mapped[float | None] = mapped_column(
        "efftimezeropointscale", REAL, nullable=True
    )
    magLim: Mapped[float | None] = mapped_column("maglim", REAL, nullable=True)
    decl: Mapped[float | None] = mapped_column(
        "decl", DOUBLE_PRECISION, nullable=True
    )
    ccdVisitId: Mapped[int | None] = mapped_column(
        "ccdvisitid", BigInteger, nullable=True
    )
    detector: Mapped[int] = mapped_column(
        "detector", BigInteger, nullable=False
    )
    seeing: Mapped[float | None] = mapped_column(
        "seeing", DOUBLE_PRECISION, nullable=True
    )
    skyRotation: Mapped[float | None] = mapped_column(
        "skyrotation", DOUBLE_PRECISION, nullable=True
    )
    expMidpt: Mapped[datetime | None] = mapped_column(
        "expmidpt", DateTime(timezone=False), nullable=True
    )
    expMidptMJD: Mapped[float | None] = mapped_column(
        "expmidptmjd", DOUBLE_PRECISION, nullable=True
    )
    obsStart: Mapped[datetime | None] = mapped_column(
        "obsstart", DateTime(timezone=False), nullable=True
    )
    obsStartMJD: Mapped[float | None] = mapped_column(
        "obsstartmjd", DOUBLE_PRECISION, nullable=True
    )
    darkTime: Mapped[float | None] = mapped_column(
        "darktime", DOUBLE_PRECISION, nullable=True
    )
    xSize: Mapped[int | None] = mapped_column("xsize", Integer, nullable=True)
    ySize: Mapped[int | None] = mapped_column("ysize", Integer, nullable=True)
    llcra: Mapped[float | None] = mapped_column(
        "llcra", DOUBLE_PRECISION, nullable=True
    )
    llcdec: Mapped[float | None] = mapped_column(
        "llcdec", DOUBLE_PRECISION, nullable=True
    )
    ulcra: Mapped[float | None] = mapped_column(
        "ulcra", DOUBLE_PRECISION, nullable=True
    )
    ulcdec: Mapped[float | None] = mapped_column(
        "ulcdec", DOUBLE_PRECISION, nullable=True
    )
    urcra: Mapped[float | None] = mapped_column(
        "urcra", DOUBLE_PRECISION, nullable=True
    )
    urcdec: Mapped[float | None] = mapped_column(
        "urcdec", DOUBLE_PRECISION, nullable=True
    )
    lrcra: Mapped[float | None] = mapped_column(
        "lrcra", DOUBLE_PRECISION, nullable=True
    )
    lrcdec: Mapped[float | None] = mapped_column(
        "lrcdec", DOUBLE_PRECISION, nullable=True
    )
    wcsPreliminaryDetectorPointingResidual: Mapped[float | None] = (
        mapped_column(
            "wcspreliminarydetectorpointingresidual",
            DOUBLE_PRECISION,
            nullable=True,
        )
    )
    wcsPreliminaryVisitPointingResidual: Mapped[float | None] = mapped_column(
        "wcspreliminaryvisitpointingresidual", DOUBLE_PRECISION, nullable=True
    )
