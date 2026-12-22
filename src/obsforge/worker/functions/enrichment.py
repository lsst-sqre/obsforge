"""Worker functions for visit enrichment jobs."""

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, cast

import structlog
from arq.worker import Retry
from lsst.daf.butler import LabeledButlerFactory, MissingDatasetTypeError
from lsst.dax.obscore import ExporterConfig
from pydantic import SecretStr
from safir.dependencies.db_session import db_session_dependency
from sqlalchemy.ext.asyncio import AsyncSession

from obsforge.adapters import (
    ButlerAdapter,
    ButlerDatasetNotFoundError,
    ButlerVisitRecords,
    DaxObsCoreAdapter,
    ObsCoreDatasetNotFoundError,
)
from obsforge.config import config
from obsforge.exceptions import (
    InvalidEnrichmentJobTransitionError,
    UnknownEnrichmentJobError,
)
from obsforge.models import (
    ObsCoreUpsert,
    SerializedEnrichmentJob,
    VisitRegistration,
)
from obsforge.services import EnrichmentJobService
from obsforge.storage import EnrichmentJobStore

__all__ = [
    "EnrichmentRetriesExhaustedError",
    "MissingWorkerContextError",
    "ObsCoreVisitMismatchError",
    "enrich_visit",
    "run_enrichment",
]


class EnrichmentRetriesExhaustedError(RuntimeError):
    """Raised when an enrichment job exhausts all arq attempts."""

    def __init__(self) -> None:
        super().__init__("Enrichment retries exhausted")


class MissingWorkerContextError(RuntimeError):
    """Raised when required worker context is missing."""

    def __init__(self, key: str | None = None) -> None:
        self.key = key
        if key:
            msg = f"Worker context missing {key!r}"
        else:
            msg = "Worker context is required for visit enrichment"
        super().__init__(msg)


class ObsCoreVisitMismatchError(ValueError):
    """Raised when the exporter returns a record for a different visit."""


def _required_context_value(
    context: Mapping[str, Any] | None, key: str
) -> Any:
    if context is None:
        raise MissingWorkerContextError
    value = context.get(key)
    if value is None:
        raise MissingWorkerContextError(key)
    return value


def _dataset_lookup_log_fields(
    error: Exception, obscore_dataset_type: str | None
) -> dict[str, str | list[str] | None]:
    """Return the context available for dataset lookup failures."""
    if isinstance(error, ButlerDatasetNotFoundError):
        return {
            "butler_label": config.butler_label,
            "dataset_id": str(error.dataset_id),
            "dataset_type": error.dataset_type,
        }
    if isinstance(error, ObsCoreDatasetNotFoundError):
        return {
            "butler_label": config.butler_label,
            "dataset_type": obscore_dataset_type,
            "missing_dataset_ids": [
                str(dataset_id) for dataset_id in error.missing_dataset_ids
            ],
        }
    if isinstance(error, MissingDatasetTypeError):
        return {"butler_label": config.butler_label}
    return {}


async def enrich_visit(
    job_id: int,
    *,
    session: AsyncSession,
    context: Mapping[str, Any] | None = None,
) -> SerializedEnrichmentJob | None:
    """Run the actual visit enrichment workflow.

    Retrieve ObsCore, Visit, and VisitDetector records for the registered
    visit. Upsert the outputs and complete the job in one transaction.
    """
    store = EnrichmentJobStore(session)
    job = await store.get(job_id)
    registration = VisitRegistration.model_validate(job.registration_payload)
    butler_access_token = cast(
        "SecretStr", _required_context_value(context, "butler_access_token")
    )
    butler_factory = cast(
        "LabeledButlerFactory",
        _required_context_value(context, "labeled_butler_factory"),
    )
    access_token = butler_access_token.get_secret_value()
    obscore_adapter = DaxObsCoreAdapter(
        butler_factory=butler_factory,
        butler_label=config.butler_label,
        config=cast(
            "ExporterConfig",
            _required_context_value(context, "obscore_config"),
        ),
        dataset_type=cast(
            "str",
            _required_context_value(context, "obscore_dataset_type"),
        ),
        access_token=access_token,
    )
    butler_adapter = ButlerAdapter(
        butler_factory=butler_factory,
        butler_label=config.butler_label,
        access_token=access_token,
        visit_dataset_type=cast(
            "str", _required_context_value(context, "visit_dataset_type")
        ),
        visit_detector_dataset_type=cast(
            "str",
            _required_context_value(context, "visit_detector_dataset_type"),
        ),
    )

    def fetch_records() -> tuple[list[ObsCoreUpsert], ButlerVisitRecords]:
        obscore_records = list(
            obscore_adapter.iter_visit_records(registration)
        )
        for record in obscore_records:
            if (record.instrument_name, record.lsst_visit) != (
                job.instrument,
                job.visit,
            ):
                raise ObsCoreVisitMismatchError(
                    f"ObsCore record {record.obs_id} has instrument "
                    f"{record.instrument_name!r} and visit "
                    f"{record.lsst_visit}, expected instrument "
                    f"{job.instrument!r} and visit {job.visit}"
                )
        visit_records = butler_adapter.fetch_visit_records(registration)
        return obscore_records, visit_records

    records, visit_records = await asyncio.to_thread(fetch_records)
    visit = visit_records.visit
    linked_records = [
        record.model_copy(
            update={"instrument": visit.instrument, "visitid": visit.visitId}
        )
        for record in records
    ]

    return await store.complete_with_outputs(
        job_id, visit, visit_records.detectors, linked_records
    )


async def run_enrichment(ctx: dict[Any, Any], job_id: int) -> None:
    """Run one enrichment job from the arq worker."""
    job_try = int(ctx.get("job_try", 1))
    logger = ctx.get("logger", structlog.get_logger("obsforge.worker"))
    logger = logger.bind(
        enrichment_job_id=job_id,
        job_try=job_try,
        max_tries=config.enrichment_max_tries,
    )
    session_generator = db_session_dependency()
    session = await anext(session_generator)
    service = EnrichmentJobService(EnrichmentJobStore(session), logger=logger)
    try:
        try:
            await service.mark_executing(job_id)
        except InvalidEnrichmentJobTransitionError as e:
            logger.debug("Skipping terminal enrichment job", phase=e.current)
            return
        completed = await enrich_visit(job_id, session=session, context=ctx)
        if completed is not None:
            logger.info(
                "Completed enrichment job",
                visit=completed.visit,
                instrument=completed.instrument,
                day_obs=completed.day_obs,
                phase=completed.phase.value,
            )
    except UnknownEnrichmentJobError:
        logger.debug("Skipping missing enrichment job")
    except Retry as e:
        if job_try < config.enrichment_max_tries:
            logger.debug("Retrying enrichment job")
            raise
        logger.warning("Enrichment retries exhausted")
        with suppress(UnknownEnrichmentJobError):
            await service.mark_failed(
                job_id,
                error_code="RetriesExhausted",
                error_message=(
                    "Enrichment job exhausted "
                    f"{config.enrichment_max_tries} arq attempts"
                ),
            )
        raise EnrichmentRetriesExhaustedError from e
    except asyncio.CancelledError:
        with suppress(UnknownEnrichmentJobError):
            await service.mark_failed(
                job_id,
                error_code="JobAborted",
                error_message="Enrichment job aborted",
            )
        raise
    except Exception as e:
        error_code = type(e).__name__
        error_message = str(e)
        # arq owns traceback logging for failures raised by this worker.
        logger.error(  # noqa: TRY400
            "Enrichment job failed",
            error_code=error_code,
            error_message=error_message,
            **_dataset_lookup_log_fields(e, ctx.get("obscore_dataset_type")),
        )
        with suppress(UnknownEnrichmentJobError):
            await service.mark_failed(
                job_id, error_code=error_code, error_message=error_message
            )
        raise
    finally:
        await session_generator.aclose()
