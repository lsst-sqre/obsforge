"""Business logic for visit enrichment jobs."""

from collections.abc import Sequence
from typing import Protocol

import structlog
from structlog.stdlib import BoundLogger

from obsforge.models import (
    SerializedEnrichmentJob,
    StoredEnrichmentJob,
    VisitRegistration,
)
from obsforge.schema import EnrichmentJobPhase

__all__ = ["EnrichmentJobService", "EnrichmentQueueNotConfiguredError"]


class EnrichmentQueueNotConfiguredError(RuntimeError):
    """Raised when queue-only enrichment behavior is used without a queue."""

    def __init__(self) -> None:
        super().__init__("Enrichment queue is not configured")


class EnrichmentJobStoreProtocol(Protocol):
    """Storage operations required by `EnrichmentJobService`."""

    async def add_or_get(
        self, registration: VisitRegistration
    ) -> SerializedEnrichmentJob: ...

    async def add_or_get_internal(
        self, registration: VisitRegistration
    ) -> StoredEnrichmentJob: ...

    async def set_arq_job_id_and_mark_queued(
        self, job_id: int, arq_job_id: str
    ) -> SerializedEnrichmentJob: ...

    async def get(self, job_id: int) -> SerializedEnrichmentJob: ...

    async def get_internal(self, job_id: int) -> StoredEnrichmentJob: ...

    async def purge(
        self, job_id: int, *, allowed_phases: Sequence[EnrichmentJobPhase]
    ) -> SerializedEnrichmentJob: ...

    async def mark_queued(self, job_id: int) -> SerializedEnrichmentJob: ...

    async def mark_executing(self, job_id: int) -> SerializedEnrichmentJob: ...

    async def mark_completed(self, job_id: int) -> SerializedEnrichmentJob: ...

    async def mark_failed(
        self, job_id: int, *, error_code: str, error_message: str
    ) -> SerializedEnrichmentJob: ...


class EnrichmentQueueStoreProtocol(Protocol):
    """Queue operations required by `EnrichmentJobService`."""

    async def enqueue(self, job_id: int) -> str: ...

    async def abort(self, arq_job_id: str) -> bool: ...

    async def status(self, arq_job_id: str) -> str | None: ...

    async def succeeded(self, arq_job_id: str) -> bool | None: ...


class EnrichmentJobService:
    """Apply enrichment workflow rules around durable job state."""

    def __init__(
        self,
        store: EnrichmentJobStoreProtocol,
        queue: EnrichmentQueueStoreProtocol | None = None,
        logger: BoundLogger | None = None,
    ) -> None:
        self._store = store
        self._queue = queue
        self._logger = logger or structlog.get_logger("obsforge")

    async def register_visit(
        self, registration: VisitRegistration
    ) -> SerializedEnrichmentJob:
        """Register one visit for enrichment.

        Duplicate registration is handled idempotently by storage, returning
        the existing job for the visit.
        """
        if self._queue is None:
            job = await self._store.add_or_get(registration)
            self._logger_for_job(job).info("Registered enrichment job")
            return job

        job = await self._store.add_or_get_internal(registration)
        if self._should_enqueue(job):
            self._logger_for_job(job).info("Registered enrichment job")
            arq_job_id = await self._queue.enqueue(job.id)
            queued = await self._store.set_arq_job_id_and_mark_queued(
                job.id, arq_job_id
            )
            self._logger_for_job(queued).info("Queued enrichment job")
            return queued
        self._logger_for_job(job).debug(
            "Enrichment job already registered",
            arq_job_id=job.arq_job_id,
        )
        return self._public(job)

    async def get(self, job_id: int) -> SerializedEnrichmentJob:
        """Retrieve an enrichment job with live queue status overlay."""
        if self._queue is None:
            return await self._store.get(job_id)

        job = await self._store.get_internal(job_id)
        if not job.arq_job_id:
            return self._public(job)

        status = await self._queue.status(job.arq_job_id)
        if status == "in_progress" and job.phase == EnrichmentJobPhase.QUEUED:
            self._logger_for_job(job).debug(
                "Overlaying enrichment job queue status",
                arq_job_id=job.arq_job_id,
                arq_status=status,
                overlay_phase=EnrichmentJobPhase.EXECUTING.value,
            )
            return self._public(
                job.model_copy(update={"phase": EnrichmentJobPhase.EXECUTING})
            )
        if status == "complete" and job.phase in (
            EnrichmentJobPhase.PENDING,
            EnrichmentJobPhase.QUEUED,
            EnrichmentJobPhase.EXECUTING,
        ):
            success = await self._queue.succeeded(job.arq_job_id)
            if success is False:
                self._logger_for_job(job).debug(
                    "Overlaying enrichment job queue status",
                    arq_job_id=job.arq_job_id,
                    arq_status=status,
                    arq_success=success,
                    overlay_phase=EnrichmentJobPhase.ERROR.value,
                )
                return self._public(
                    job.model_copy(
                        update={
                            "phase": EnrichmentJobPhase.ERROR,
                            "error_code": "WorkerError",
                            "error_message": "Enrichment worker failed",
                        }
                    )
                )
            if success is True:
                self._logger_for_job(job).debug(
                    "Overlaying enrichment job queue status",
                    arq_job_id=job.arq_job_id,
                    arq_status=status,
                    arq_success=success,
                    overlay_phase=EnrichmentJobPhase.COMPLETED.value,
                )
                return self._public(
                    job.model_copy(
                        update={"phase": EnrichmentJobPhase.COMPLETED}
                    )
                )
        return self._public(job)

    async def purge(self, job_id: int) -> None:
        """Permanently delete a terminal job and its visit outputs."""
        job = await self._store.purge(
            job_id,
            allowed_phases=(
                EnrichmentJobPhase.COMPLETED,
                EnrichmentJobPhase.ERROR,
            ),
        )
        self._logger_for_job(job).info("Purged enrichment job and outputs")

    async def abort(self, job_id: int) -> bool:
        """Abort an enqueued enrichment job."""
        if self._queue is None:
            raise EnrichmentQueueNotConfiguredError

        job = await self._store.get_internal(job_id)
        if not job.arq_job_id or not await self._queue.abort(job.arq_job_id):
            return False
        failed = await self._store.mark_failed(
            job_id,
            error_code="JobAborted",
            error_message="Enrichment job aborted",
        )
        self._logger_for_job(failed).info(
            "Aborted enrichment job",
            error_code="JobAborted",
            error_message="Enrichment job aborted",
        )
        return True

    async def mark_queued(self, job_id: int) -> SerializedEnrichmentJob:
        """Mark a registered job as queued without regressing active jobs."""
        job = await self._store.mark_queued(job_id)
        self._logger_for_job(job).info("Marked enrichment job queued")
        return job

    async def mark_executing(self, job_id: int) -> SerializedEnrichmentJob:
        """Mark a queued job as executing."""
        job = await self._store.mark_executing(job_id)
        self._logger_for_job(job).info("Marked enrichment job executing")
        return job

    async def mark_completed(self, job_id: int) -> SerializedEnrichmentJob:
        """Mark an executing job as completed."""
        job = await self._store.mark_completed(job_id)
        self._logger_for_job(job).info("Completed enrichment job")
        return job

    async def mark_failed(
        self, job_id: int, *, error_code: str, error_message: str
    ) -> SerializedEnrichmentJob:
        """Record a failed enrichment attempt."""
        job = await self._store.mark_failed(
            job_id, error_code=error_code, error_message=error_message
        )
        self._logger_for_job(job).info(
            "Failed enrichment job",
            error_code=error_code,
            error_message=error_message,
        )
        return job

    def _should_enqueue(self, job: StoredEnrichmentJob) -> bool:
        return (
            job.phase
            in {
                EnrichmentJobPhase.PENDING,
                EnrichmentJobPhase.QUEUED,
            }
            and not job.arq_job_id
        )

    def _public(self, job: StoredEnrichmentJob) -> SerializedEnrichmentJob:
        return SerializedEnrichmentJob.model_validate(
            job.model_dump(exclude={"arq_job_id"})
        )

    def _logger_for_job(
        self, job: SerializedEnrichmentJob | StoredEnrichmentJob
    ) -> BoundLogger:
        return self._logger.bind(
            enrichment_job_id=job.id,
            visit=job.visit,
            instrument=job.instrument,
            day_obs=job.day_obs,
            phase=job.phase.value,
        )
