"""Storage for the outputs of one visit enrichment."""

from collections.abc import Sequence

from safir.database import retry_async_transaction
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from obsforge.models import ObsCoreUpsert, VisitDetectorUpsert, VisitUpsert
from obsforge.schema import ObsCore, Visit, VisitDetector

from .obscore import ObsCoreStore
from .visit import VisitDetectorStore, VisitStore

__all__ = ["EnrichmentOutputStore"]


class EnrichmentOutputStore:
    """Write or delete the outputs of a visit enrichment."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._visits = VisitStore(session)
        self._detectors = VisitDetectorStore(session)
        self._obscore = ObsCoreStore(session)

    @retry_async_transaction
    async def write(
        self,
        visit: VisitUpsert,
        detectors: Sequence[VisitDetectorUpsert],
        obscore: Sequence[ObsCoreUpsert],
    ) -> None:
        """Upsert the visit, its detectors, and its ObsCore records."""
        async with self._session.begin():
            await self.write_in_transaction(visit, detectors, obscore)

    async def write_in_transaction(
        self,
        visit: VisitUpsert,
        detectors: Sequence[VisitDetectorUpsert],
        obscore: Sequence[ObsCoreUpsert],
    ) -> None:
        """Write the outputs within a transaction opened by the caller."""
        await self._visits.upsert_in_transaction(visit)
        await self._detectors.upsert_many_in_transaction(detectors)
        await self._obscore.upsert_many_in_transaction(obscore)

    async def delete_in_transaction(
        self, *, instrument: str, visit_id: int
    ) -> None:
        """Delete all outputs for an instrument and visit ID."""
        await self._session.execute(
            delete(VisitDetector).where(
                VisitDetector.instrument == instrument,
                VisitDetector.visitId == visit_id,
            )
        )
        await self._session.execute(
            delete(Visit).where(
                Visit.instrument == instrument, Visit.visitId == visit_id
            )
        )
        await self._session.execute(
            delete(ObsCore).where(
                ObsCore.instrument_name == instrument,
                ObsCore.lsst_visit == visit_id,
            )
        )
