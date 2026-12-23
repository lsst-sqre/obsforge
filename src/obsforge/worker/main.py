"""Configuration for the ObsForge arq worker."""

import logging
import uuid
from pathlib import Path
from typing import Any, ClassVar

import structlog
from lsst.daf.butler import (
    ButlerConfig,
    LabeledButlerFactory,
    MissingDatasetTypeError,
)
from lsst.dax.obscore import ExporterConfig
from pydantic import BaseModel, HttpUrl, SecretStr
from safir.dependencies.db_session import db_session_dependency
from safir.logging import add_log_severity, configure_logging
from structlog.processors import JSONRenderer, format_exc_info
from structlog.stdlib import BoundLogger, ProcessorFormatter, add_logger_name

from obsforge.adapters import (
    ButlerDatasetCardinalityError,
    ButlerDatasetInstrumentError,
    ButlerDatasetNotFoundError,
    ButlerDatasetTypeError,
    MissingObsCoreDatasetError,
    ObsCoreDatasetNotFoundError,
    VisitNotFoundInDatasetError,
)
from obsforge.config import config
from obsforge.worker.functions import run_enrichment

__all__ = ["WorkerSettings", "shutdown", "startup"]


class _WorkerObsCoreSettings(BaseModel):
    """Required settings for worker Butler enrichment."""

    butler_repository: HttpUrl | Path
    butler_access_token: SecretStr
    obscore_config: HttpUrl | Path


def _keep_arq_record(record: logging.LogRecord) -> bool:
    """Skip known dataset failures already logged by ObsForge."""
    return not (
        record.exc_info
        and isinstance(
            record.exc_info[1],
            (
                MissingDatasetTypeError,
                ButlerDatasetCardinalityError,
                ButlerDatasetInstrumentError,
                ButlerDatasetNotFoundError,
                ButlerDatasetTypeError,
                MissingObsCoreDatasetError,
                ObsCoreDatasetNotFoundError,
                VisitNotFoundInDatasetError,
            ),
        )
    )


def _configure_arq_logging() -> None:
    """Emit each arq worker log as one JSON record after startup."""
    handler = logging.StreamHandler()
    handler.addFilter(_keep_arq_record)
    handler.setFormatter(
        ProcessorFormatter(
            foreign_pre_chain=[add_logger_name, add_log_severity],
            processors=[
                ProcessorFormatter.remove_processors_meta,
                format_exc_info,
                JSONRenderer(),
            ],
        )
    )
    logger = logging.getLogger("arq.worker")
    logger.handlers = [handler]
    # Keep inheriting the level set by the arq CLI on its parent logger.
    logger.propagate = False


def _initialize_obscore_context(
    ctx: dict[Any, Any], logger: BoundLogger
) -> None:
    settings = _WorkerObsCoreSettings.model_validate(
        config, from_attributes=True
    )
    ctx["labeled_butler_factory"] = LabeledButlerFactory(
        repositories={config.butler_label: str(settings.butler_repository)}
    )
    ctx["obscore_config"] = ExporterConfig.model_validate(
        ButlerConfig(str(settings.obscore_config))
    )
    ctx["obscore_dataset_type"] = config.obscore_dataset_type
    ctx["visit_dataset_type"] = config.visit_dataset_type
    ctx["visit_detector_dataset_type"] = config.visit_detector_dataset_type
    ctx["butler_access_token"] = settings.butler_access_token
    logger.info(
        "Initialized Butler enrichment resources",
        butler_label=config.butler_label,
        obscore_dataset_type=config.obscore_dataset_type,
        visit_dataset_type=config.visit_dataset_type,
        visit_detector_dataset_type=config.visit_detector_dataset_type,
    )


async def startup(ctx: dict[Any, Any]) -> None:
    """Set up shared worker resources."""
    configure_logging(
        profile=config.log_profile,
        log_level=config.log_level,
        name="obsforge",
    )
    _configure_arq_logging()
    logger = structlog.get_logger("obsforge.worker").bind(
        worker_instance=uuid.uuid4().hex
    )
    ctx["logger"] = logger
    _initialize_obscore_context(ctx, logger)
    await db_session_dependency.initialize(
        config.database_url,
        config.database_password,
        isolation_level="REPEATABLE READ",
    )
    logger.info("Worker start up complete")


async def shutdown(ctx: dict[Any, Any]) -> None:
    """Clean up shared worker resources."""
    logger = ctx.get("logger", structlog.get_logger("obsforge.worker"))
    logger.info("Running worker shutdown")
    ctx.pop("labeled_butler_factory", None)
    ctx.pop("obscore_config", None)
    ctx.pop("obscore_dataset_type", None)
    ctx.pop("visit_dataset_type", None)
    ctx.pop("visit_detector_dataset_type", None)
    ctx.pop("butler_access_token", None)
    await db_session_dependency.aclose()
    logger.info("Worker shutdown complete")


class WorkerSettings:
    """Configuration for the arq worker."""

    functions: ClassVar = [run_enrichment]
    redis_settings: ClassVar = config.arq_redis_settings
    queue_name: ClassVar = config.arq_queue_name
    max_tries: ClassVar = config.enrichment_max_tries
    on_startup: ClassVar = startup
    on_shutdown: ClassVar = shutdown
    allow_abort_jobs: ClassVar = True
