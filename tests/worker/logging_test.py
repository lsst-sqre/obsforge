"""Tests for logging failed enrichment jobs through arq."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any, override
from uuid import UUID, uuid4

import pytest
import structlog
from arq.connections import create_pool
from arq.jobs import JobResult
from arq.worker import create_worker
from lsst.daf.butler import DimensionUniverse, MissingDatasetTypeError
from pydantic import SecretStr
from safir.logging import Profile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import obsforge.adapters.obscore as obscore_adapter
from obsforge.adapters import (
    ButlerDatasetCardinalityError,
    ButlerDatasetInstrumentError,
    ButlerDatasetNotFoundError,
    ButlerDatasetTypeError,
    DaxObsCoreAdapter,
    MissingObsCoreDatasetError,
    ObsCoreDatasetNotFoundError,
    VisitNotFoundInDatasetError,
)
from obsforge.config import config
from obsforge.schema import EnrichmentJobPhase, ObsCore, Visit, VisitDetector
from obsforge.storage import EnrichmentJobStore
from obsforge.worker import main as worker_main
from tests.support.butler import FakeButler, FakeButlerFactory, FakeDatasetRef
from tests.support.obscore import (
    DATASET_ID,
    SECOND_DATASET_ID,
    make_obscore_row,
    make_obscore_upsert,
)
from tests.support.registration import make_visit_registration
from tests.support.visit import (
    INSTRUMENT,
    SECOND_INSTRUMENT,
    VISIT_ID,
    make_visit_detector_table,
    make_visit_table,
)


@pytest.fixture
def restore_worker_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Restore the logging configuration after captured worker output."""
    loggers = [logging.getLogger(name) for name in ("obsforge", "arq.worker")]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        monkeypatch.setattr(logger, "handlers", logger.handlers.copy())
        monkeypatch.setattr(logger, "propagate", logger.propagate)
    structlog_config = structlog.get_config()
    yield
    structlog.configure(**structlog_config)
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)


@pytest.fixture
def obscore_dataset_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Configure worker startup for tests with a stubbed Butler."""
    dataset_type = "preliminary_visit_image"
    exporter_config = tmp_path / "prompt.yaml"
    exporter_config.write_text(
        "facility_name: Test\n"
        "collections: [Prompt/Available]\n"
        "dataset_types:\n"
        f"  {dataset_type}:\n"
        "    dataproduct_type: image\n"
        "    calib_level: 2\n"
    )
    monkeypatch.setattr(config, "butler_label", "prompt")
    monkeypatch.setattr(config, "butler_repository", tmp_path)
    monkeypatch.setattr(config, "butler_access_token", SecretStr("test-token"))
    monkeypatch.setattr(config, "obscore_config", exporter_config)
    monkeypatch.setattr(config, "obscore_dataset_type", dataset_type)
    monkeypatch.setattr(config, "visit_dataset_type", "visit_table")
    monkeypatch.setattr(
        config, "visit_detector_dataset_type", "visit_detector_table"
    )
    monkeypatch.setattr(config, "log_profile", Profile.production)
    return dataset_type


async def run_failed_arq_job(job_id: int) -> JobResult:
    """Run a job on an isolated queue and verify it fails without retrying."""
    queue_name = f"arq:test:{uuid4().hex}"
    redis = await create_pool(config.arq_redis_settings)
    worker = create_worker(
        dict(vars(worker_main.WorkerSettings)),
        redis_pool=redis,
        queue_name=queue_name,
        burst=True,
        handle_signals=False,
    )
    try:
        queued = await redis.enqueue_job(
            "run_enrichment", job_id, _queue_name=queue_name
        )
        assert queued is not None
        await worker.async_run()
        result = await queued.result_info()
        assert result is not None
        assert result.success is False
        assert result.job_try == 1
        assert worker.jobs_failed == 1
        assert worker.jobs_retried == 0
        return result
    finally:
        await worker.close()


def read_error_logs(
    capsys: pytest.CaptureFixture[str],
) -> tuple[list[dict[str, Any]], int]:
    """Collect JSON error events and count tracebacks across both streams."""
    captured = capsys.readouterr()
    output = captured.out + captured.err
    events = [
        json.loads(line)
        for line in output.splitlines()
        if line.startswith("{")
    ]
    errors = [event for event in events if event["severity"] == "error"]
    return errors, output.count("Traceback (most recent")


@pytest.mark.asyncio
@pytest.mark.usefixtures("restore_worker_logging")
@pytest.mark.parametrize(
    ("error_type", "failing_dataset_type"),
    [
        (MissingDatasetTypeError, "preliminary_visit_image"),
        (MissingDatasetTypeError, "custom_visit_table"),
        (MissingDatasetTypeError, "custom_visit_detector_table"),
        (ButlerDatasetNotFoundError, "custom_visit_table"),
        (ButlerDatasetNotFoundError, "custom_visit_detector_table"),
        (RuntimeError, "preliminary_visit_image"),
    ],
)
async def test_arq_enrichment_failure_logging(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    obscore_dataset_type: str,
    *,
    error_type: type[Exception],
    failing_dataset_type: str,
) -> None:
    """Expected failures log once and unexpected ones have one JSON stack."""
    visit_dataset_type = "custom_visit_table"
    visit_detector_dataset_type = "custom_visit_detector_table"
    monkeypatch.setattr(config, "visit_dataset_type", visit_dataset_type)
    monkeypatch.setattr(
        config, "visit_detector_dataset_type", visit_detector_dataset_type
    )
    visit_dataset_id, detector_dataset_id = uuid4(), uuid4()
    registered_types = {
        DATASET_ID: obscore_dataset_type,
        visit_dataset_id: visit_dataset_type,
        detector_dataset_id: visit_detector_dataset_type,
    }
    error: Exception
    if error_type is ButlerDatasetNotFoundError:
        missing_dataset_id = next(
            dataset_id
            for dataset_id, name in registered_types.items()
            if name == failing_dataset_type
        )
        error = ButlerDatasetNotFoundError(missing_dataset_id)
    else:
        error = error_type(
            f"Dataset type {failing_dataset_type!r} is unavailable"
        )

    class FailingButler(FakeButler):
        dimensions = DimensionUniverse()

        def get_dataset_type(self, name: str) -> None:
            assert name == failing_dataset_type
            raise error

        @override
        def get_dataset(self, dataset_id: UUID) -> FakeDatasetRef | None:
            if registered_types[dataset_id] == failing_dataset_type:
                if isinstance(error, ButlerDatasetNotFoundError):
                    return None
                raise error
            return super().get_dataset(dataset_id)

    if failing_dataset_type != obscore_dataset_type:
        monkeypatch.setattr(
            DaxObsCoreAdapter, "iter_visit_records", lambda *_: iter(())
        )
    butler_factory = FakeButlerFactory(
        FailingButler(
            {visit_dataset_id: (visit_dataset_type, make_visit_table())}
        )
    )
    monkeypatch.setattr(
        worker_main, "LabeledButlerFactory", lambda **kwargs: butler_factory
    )
    store = EnrichmentJobStore(db_session)
    registration = make_visit_registration(
        datasets=[
            {"dataset_type": name, "id": dataset_id}
            for dataset_id, name in registered_types.items()
        ]
    )
    created = await store.add_or_get(registration)
    await store.mark_queued(created.id)
    result = await run_failed_arq_job(created.id)
    assert type(result.result) is error_type
    assert str(result.result) == str(error)

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == error_type.__name__
    assert seen.error_message == str(error)

    errors, tracebacks = read_error_logs(capsys)
    failure, *arq_errors = errors
    assert failure["event"] == "Enrichment job failed"
    assert failure["enrichment_job_id"] == created.id
    assert failure["job_try"] == 1
    assert failure["error_code"] == error_type.__name__
    assert failure["error_message"] == str(error)
    assert "exception" not in failure

    if isinstance(
        error, (MissingDatasetTypeError, ButlerDatasetNotFoundError)
    ):
        assert failure["butler_label"] == "prompt"
        if isinstance(error, ButlerDatasetNotFoundError):
            assert isinstance(result.result, ButlerDatasetNotFoundError)
            assert result.result.dataset_id == error.dataset_id
            assert result.result.dataset_type == failing_dataset_type
            assert failure["dataset_id"] == str(error.dataset_id)
            assert failure["dataset_type"] == failing_dataset_type
        else:
            assert "dataset_id" not in failure
        assert arq_errors == []
        assert tracebacks == 0
    else:
        (arq_error,) = arq_errors
        assert arq_error["logger"] == "arq.worker"
        assert f"RuntimeError: {error}" in arq_error["exception"]
        assert tracebacks == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("restore_worker_logging")
@pytest.mark.parametrize(
    "error_type",
    [
        ButlerDatasetCardinalityError,
        ButlerDatasetTypeError,
        ButlerDatasetInstrumentError,
        VisitNotFoundInDatasetError,
    ],
)
async def test_arq_logs_visit_dataset_validation_failure_once(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    obscore_dataset_type: str,
    error_type: type[ValueError],
) -> None:
    """Visit validation fails once and preserves the diagnostic in arq."""
    visit_id, detector_id = uuid4(), uuid4()
    registered_datasets = [
        {"dataset_type": obscore_dataset_type, "id": DATASET_ID},
        {"dataset_type": "visit_detector_table", "id": detector_id},
    ]
    if error_type is not ButlerDatasetCardinalityError:
        registered_datasets.append(
            {"dataset_type": "visit_table", "id": visit_id}
        )

    actual_type = "visit_table"
    actual_instrument = INSTRUMENT
    table_visit = VISIT_ID
    expected_error: ValueError
    if error_type is ButlerDatasetCardinalityError:
        expected_error = ButlerDatasetCardinalityError("visit_table", 0)
    elif error_type is ButlerDatasetTypeError:
        actual_type = "other_table"
        expected_error = ButlerDatasetTypeError(
            visit_id, expected="visit_table", actual=actual_type
        )
    elif error_type is ButlerDatasetInstrumentError:
        actual_instrument = SECOND_INSTRUMENT
        expected_error = ButlerDatasetInstrumentError(
            visit_id, expected=INSTRUMENT, actual=actual_instrument
        )
    else:
        table_visit = VISIT_ID + 1
        expected_error = VisitNotFoundInDatasetError(VISIT_ID, "visit_table")

    butler = FakeButler(
        {
            visit_id: (
                actual_type,
                make_visit_table(rows=[{"visitId": table_visit}]),
            ),
            detector_id: ("visit_detector_table", make_visit_detector_table()),
        },
        instruments={visit_id: actual_instrument},
    )
    butler_factory = FakeButlerFactory(butler)
    monkeypatch.setattr(
        worker_main, "LabeledButlerFactory", lambda **_: butler_factory
    )
    record = make_obscore_upsert(lsst_visit=VISIT_ID)
    monkeypatch.setattr(
        DaxObsCoreAdapter, "iter_visit_records", lambda *_: iter((record,))
    )

    registration = make_visit_registration(
        visit=VISIT_ID, datasets=registered_datasets
    )
    store = EnrichmentJobStore(db_session)
    job = await store.add_or_get(registration)
    await store.mark_queued(job.id)

    result = await run_failed_arq_job(job.id)

    assert type(result.result) is error_type
    assert str(result.result) == str(expected_error)
    assert vars(result.result) == vars(expected_error)
    failed = await store.get(job.id)
    assert failed.phase == EnrichmentJobPhase.ERROR
    assert failed.error_code == error_type.__name__
    assert failed.error_message == str(expected_error)
    for model in (ObsCore, Visit, VisitDetector):
        assert (
            await db_session.scalar(select(func.count()).select_from(model))
            == 0
        )

    errors, tracebacks = read_error_logs(capsys)
    (failure,) = errors
    assert failure["logger"] == "obsforge.worker"
    assert failure["event"] == "Enrichment job failed"
    assert failure["enrichment_job_id"] == job.id
    assert failure["error_code"] == error_type.__name__
    assert failure["error_message"] == str(expected_error)
    assert "exception" not in failure
    assert tracebacks == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("restore_worker_logging")
async def test_arq_logs_missing_obscore_registration_once(
    db_session: AsyncSession,
    capsys: pytest.CaptureFixture[str],
    obscore_dataset_type: str,
) -> None:
    """A registration without the configured ObsCore type needs no stack."""
    registration = make_visit_registration(
        datasets=[
            {"dataset_type": "visit_table", "id": uuid4()},
            {"dataset_type": "visit_detector_table", "id": uuid4()},
        ]
    )
    store = EnrichmentJobStore(db_session)
    job = await store.add_or_get(registration)
    await store.mark_queued(job.id)

    result = await run_failed_arq_job(job.id)

    error_code = "MissingObsCoreDatasetError"
    message = (
        "Registration payload does not include "
        f"{obscore_dataset_type} datasets"
    )
    assert isinstance(result.result, MissingObsCoreDatasetError)
    failed = await store.get(job.id)
    assert failed.phase == EnrichmentJobPhase.ERROR
    assert failed.error_code == error_code
    assert failed.error_message == message

    errors, tracebacks = read_error_logs(capsys)
    (failure,) = errors
    assert failure["logger"] == "obsforge.worker"
    assert failure["event"] == "Enrichment job failed"
    assert failure["enrichment_job_id"] == job.id
    assert failure["error_code"] == error_code
    assert failure["error_message"] == message
    assert "exception" not in failure
    assert tracebacks == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("restore_worker_logging")
@pytest.mark.parametrize(
    ("returned_ids", "missing_ids"),
    [
        ((DATASET_ID,), (SECOND_DATASET_ID,)),
        ((), (SECOND_DATASET_ID, DATASET_ID)),
    ],
    ids=["partial", "empty"],
)
async def test_arq_fails_on_unmatched_obscore_uuids(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    obscore_dataset_type: str,
    *,
    returned_ids: tuple[UUID, ...],
    missing_ids: tuple[UUID, ...],
) -> None:
    """A partial or empty ObsCore export prevents any job output writes."""

    class StubExporter:
        def __init__(self, *_: object) -> None:
            pass

        def iter_records(self) -> Iterator[dict[str, Any]]:
            for dataset_id in returned_ids:
                yield make_obscore_row(obs_id=str(dataset_id))

    visit_id, detector_id = uuid4(), uuid4()
    butler_factory = FakeButlerFactory(
        FakeButler(
            {
                visit_id: ("visit_table", make_visit_table()),
                detector_id: (
                    "visit_detector_table",
                    make_visit_detector_table(),
                ),
            }
        )
    )
    monkeypatch.setattr(
        worker_main, "LabeledButlerFactory", lambda **kwargs: butler_factory
    )
    monkeypatch.setattr(obscore_adapter, "ObscoreExporter", StubExporter)
    registration = make_visit_registration(
        datasets=[
            {"dataset_type": obscore_dataset_type, "id": DATASET_ID},
            {"dataset_type": obscore_dataset_type, "id": SECOND_DATASET_ID},
            {"dataset_type": "visit_table", "id": visit_id},
            {"dataset_type": "visit_detector_table", "id": detector_id},
        ]
    )
    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(registration)
    await store.mark_queued(created.id)

    result = await run_failed_arq_job(created.id)

    assert isinstance(result.result, ObsCoreDatasetNotFoundError)
    assert result.result.missing_dataset_ids == missing_ids
    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == "ObsCoreDatasetNotFoundError"
    assert seen.error_message == str(result.result)
    for model in (ObsCore, Visit, VisitDetector):
        assert (
            await db_session.scalar(select(func.count()).select_from(model))
            == 0
        )

    errors, tracebacks = read_error_logs(capsys)
    (failure,) = errors
    assert failure["event"] == "Enrichment job failed"
    assert failure["enrichment_job_id"] == created.id
    assert failure["job_try"] == 1
    assert failure["error_code"] == "ObsCoreDatasetNotFoundError"
    assert failure["butler_label"] == "prompt"
    assert failure["dataset_type"] == obscore_dataset_type
    assert failure["missing_dataset_ids"] == [
        str(value) for value in missing_ids
    ]
    assert "dataset_id" not in failure
    assert "exception" not in failure
    assert tracebacks == 0


def test_arq_logging_setup_is_idempotent(
    capsys: pytest.CaptureFixture[str], restore_worker_logging: None
) -> None:
    worker_main._configure_arq_logging()
    worker_main._configure_arq_logging()

    logging.getLogger("arq.worker").warning("Worker test message")

    captured = capsys.readouterr()
    (line,) = captured.err.splitlines()
    assert json.loads(line) == {
        "event": "Worker test message",
        "logger": "arq.worker",
        "severity": "warning",
    }
