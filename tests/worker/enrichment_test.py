"""Tests for enrichment worker functions."""

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import structlog
from arq.jobs import deserialize_result, serialize_result
from arq.worker import Retry
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError
from safir.dependencies.db_session import db_session_dependency
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs

from obsforge.adapters import (
    ButlerDatasetInstrumentError,
    ButlerVisitRecords,
    MissingObsCoreDatasetError,
    VisitNotFoundInDatasetError,
)
from obsforge.config import config
from obsforge.exceptions import (
    UnknownEnrichmentJobError,
    UnknownObsCoreRecordError,
    UnknownVisitRecordError,
)
from obsforge.models import (
    ObsCoreUpsert,
    SerializedEnrichmentJob,
    SerializedObsCore,
    VisitDetectorUpsert,
    VisitRegistration,
    VisitUpsert,
)
from obsforge.schema import EnrichmentJobPhase
from obsforge.services import EnrichmentJobService
from obsforge.storage import (
    DuplicateObsCoreBatchError,
    EnrichmentJobStore,
    EnrichmentOutputStore,
    ObsCoreStore,
    VisitDetectorStore,
    VisitStore,
)
from obsforge.worker import main as worker_main
from obsforge.worker.functions import enrichment
from obsforge.worker.main import WorkerSettings
from tests.support.butler import FakeButler, FakeButlerFactory
from tests.support.obscore import DATASET_ID, make_obscore_upsert
from tests.support.registration import make_visit_registration
from tests.support.visit import (
    CCD_VISIT_ID,
    DETECTOR_ID,
    INSTRUMENT,
    SECOND_DETECTOR_ID,
    SECOND_INSTRUMENT,
    VISIT_ID,
    make_visit_detector_table,
    make_visit_detector_upsert,
    make_visit_table,
    make_visit_upsert,
)


def make_enrichment_registration(
    visit: int,
    *,
    instrument: str = INSTRUMENT,
    visit_dataset_type: str = "visit_table",
    visit_detector_dataset_type: str = "visit_detector_table",
) -> VisitRegistration:
    """Make a registration containing every required dataset type."""
    return make_visit_registration(
        instrument=instrument,
        visit=visit,
        datasets=[
            {
                "dataset_type": "preliminary_visit_image",
                "id": DATASET_ID,
            },
            {
                "dataset_type": visit_dataset_type,
                "id": "01a1b340-154e-7fce-b26c-b671f660788f",
            },
            {
                "dataset_type": visit_detector_dataset_type,
                "id": "01a1b340-154e-7fce-b26c-b671f6607890",
            },
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_write", [False, True])
async def test_run_enrichment_marks_completed(
    app: FastAPI,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    retry_write: bool,
) -> None:
    """Test a successful worker job."""
    adapter_instances: list[Any] = []
    butler_adapter_instances: list[Any] = []
    batch_calls: list[list[tuple[str, str | None, int | None]]] = []
    write_obscore = ObsCoreStore.upsert_many_in_transaction
    visit_dataset_type = "custom_visit"
    visit_detector_dataset_type = "custom_visit_detector"

    class FakeDaxObsCoreAdapter:
        def __init__(
            self,
            *,
            butler_factory: Any,
            butler_label: str,
            config: Any,
            dataset_type: str,
            access_token: str | None = None,
        ) -> None:
            self.butler_factory = butler_factory
            self.butler_label = butler_label
            self.config = config
            self.dataset_type = dataset_type
            self.access_token = access_token
            self.registrations: list[VisitRegistration] = []
            adapter_instances.append(self)

        def iter_visit_records(
            self, registration: VisitRegistration
        ) -> Iterator[ObsCoreUpsert]:
            self.registrations.append(registration)
            dataset_id = str(registration.datasets[0].id)
            yield make_obscore_upsert(
                obs_id=f"{dataset_id}-125",
                lsst_visit=registration.visit,
                lsst_detector=125,
            )
            yield make_obscore_upsert(
                obs_id=f"{dataset_id}-126",
                lsst_visit=registration.visit,
                lsst_detector=126,
            )

    async def write_obscore_batch(
        store: ObsCoreStore, records: Sequence[ObsCoreUpsert]
    ) -> list[SerializedObsCore]:
        batch_calls.append(
            [
                (record.obs_id, record.instrument, record.visitid)
                for record in records
            ]
        )
        if retry_write and len(batch_calls) == 1:
            raise OperationalError(None, None, RuntimeError("write failed"))
        return await write_obscore(store, records)

    class FakeButlerAdapter:
        def __init__(
            self,
            *,
            butler_factory: Any,
            butler_label: str,
            access_token: str,
            visit_dataset_type: str,
            visit_detector_dataset_type: str,
        ) -> None:
            self.butler_factory = butler_factory
            self.butler_label = butler_label
            self.access_token = access_token
            self.visit_dataset_type = visit_dataset_type
            self.visit_detector_dataset_type = visit_detector_dataset_type
            self.registrations: list[VisitRegistration] = []
            butler_adapter_instances.append(self)

        def fetch_visit_records(
            self, registration: VisitRegistration
        ) -> ButlerVisitRecords:
            self.registrations.append(registration)
            visit = make_visit_upsert()
            detectors = [
                make_visit_detector_upsert(),
                make_visit_detector_upsert(
                    detectorId=SECOND_DETECTOR_ID,
                    detector=SECOND_DETECTOR_ID,
                    ccdVisitId=CCD_VISIT_ID + 1,
                ),
            ]
            return ButlerVisitRecords(visit=visit, detectors=detectors)

    store = EnrichmentJobStore(db_session)
    registration = make_enrichment_registration(
        VISIT_ID,
        visit_dataset_type=visit_dataset_type,
        visit_detector_dataset_type=visit_detector_dataset_type,
    )
    created = await store.add_or_get(registration)
    await store.mark_queued(created.id)
    monkeypatch.setattr(enrichment, "DaxObsCoreAdapter", FakeDaxObsCoreAdapter)
    monkeypatch.setattr(enrichment, "ButlerAdapter", FakeButlerAdapter)
    monkeypatch.setattr(
        ObsCoreStore, "upsert_many_in_transaction", write_obscore_batch
    )

    with (
        patch.object(
            VisitStore,
            "upsert_in_transaction",
            autospec=True,
            side_effect=VisitStore.upsert_in_transaction,
        ) as write_visit,
        patch.object(
            VisitDetectorStore,
            "upsert_many_in_transaction",
            autospec=True,
            side_effect=VisitDetectorStore.upsert_many_in_transaction,
        ) as write_detectors,
    ):
        await enrichment.run_enrichment(
            {
                "logger": structlog.get_logger("test"),
                "labeled_butler_factory": object(),
                "obscore_config": object(),
                "obscore_dataset_type": "preliminary_visit_image",
                "visit_dataset_type": visit_dataset_type,
                "visit_detector_dataset_type": visit_detector_dataset_type,
                "butler_access_token": SecretStr("worker-token"),
            },
            created.id,
        )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.COMPLETED
    assert seen.started_at is not None
    assert seen.completed_at is not None
    assert len(adapter_instances) == 1
    assert adapter_instances[0].butler_label == config.butler_label
    assert adapter_instances[0].dataset_type == "preliminary_visit_image"
    assert adapter_instances[0].access_token == "worker-token"
    assert adapter_instances[0].registrations == [registration]
    assert len(butler_adapter_instances) == 1
    assert butler_adapter_instances[0].butler_label == config.butler_label
    assert butler_adapter_instances[0].access_token == "worker-token"
    assert butler_adapter_instances[0].visit_dataset_type == visit_dataset_type
    assert (
        butler_adapter_instances[0].visit_detector_dataset_type
        == visit_detector_dataset_type
    )
    assert butler_adapter_instances[0].registrations == [registration]

    dataset_id = str(created.registration_payload["datasets"][0]["id"])
    obs_ids = [f"{dataset_id}-125", f"{dataset_id}-126"]
    expected_attempts = 2 if retry_write else 1
    linked_batch = [(obs_id, INSTRUMENT, VISIT_ID) for obs_id in obs_ids]
    assert batch_calls == [linked_batch] * expected_attempts
    assert write_visit.await_count == expected_attempts
    assert write_detectors.await_count == expected_attempts
    obscore_store = ObsCoreStore(db_session)
    first = await obscore_store.get_by_obs_id(obs_ids[0])
    second = await obscore_store.get_by_obs_id(obs_ids[1])
    assert first.obs_id == obs_ids[0]
    assert first.lsst_detector == 125
    assert (first.instrument, first.visitid) == (INSTRUMENT, VISIT_ID)
    assert second.obs_id == obs_ids[1]
    assert second.lsst_detector == 126
    assert (second.instrument, second.visitid) == (INSTRUMENT, VISIT_ID)
    visit = await VisitStore(db_session).get_by_visit_id(INSTRUMENT, VISIT_ID)
    assert visit.visit == VISIT_ID
    assert visit.physical_filter == "r_57"
    detectors = await VisitDetectorStore(db_session).get_by_visit_id(
        INSTRUMENT, VISIT_ID
    )
    assert [detector.detector for detector in detectors] == [
        DETECTOR_ID,
        SECOND_DETECTOR_ID,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second_instrument", "second_visit_id"),
    [(INSTRUMENT, VISIT_ID + 1), (SECOND_INSTRUMENT, VISIT_ID)],
)
async def test_run_enrichment_preserves_shared_detector_history(
    app: FastAPI,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    second_instrument: str,
    second_visit_id: int,
) -> None:
    """Test re-enrichment updates just one visit's detector records."""
    observations = {
        (INSTRUMENT, VISIT_ID): ("r", "r_57", 1.8),
        (second_instrument, second_visit_id): ("r", "r_57", 2.0),
    }

    class FakeDaxObsCoreAdapter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def iter_visit_records(
            self, registration: VisitRegistration
        ) -> Iterator[ObsCoreUpsert]:
            instrument = registration.instrument
            visit_id = registration.visit
            band, physical_filter, _ = observations[instrument, visit_id]
            yield make_obscore_upsert(
                obs_id=f"obscore-{instrument}-{visit_id}",
                instrument_name=instrument,
                lsst_visit=visit_id,
                lsst_band=band,
                lsst_filter=physical_filter,
            )

    class FakeButlerAdapter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def fetch_visit_records(
            self, registration: VisitRegistration
        ) -> ButlerVisitRecords:
            visit_id = registration.visit
            instrument = registration.instrument
            band, physical_filter, seeing = observations[instrument, visit_id]
            return ButlerVisitRecords(
                visit=make_visit_upsert(
                    instrument=instrument,
                    visitId=visit_id,
                    visit=visit_id,
                    physical_filter=physical_filter,
                    band=band,
                ),
                detectors=[
                    make_visit_detector_upsert(
                        instrument=instrument,
                        visitId=visit_id,
                        ccdVisitId=CCD_VISIT_ID + (visit_id - VISIT_ID),
                        physical_filter=physical_filter,
                        band=band,
                        seeing=seeing,
                    )
                ],
            )

    jobs = EnrichmentJobStore(db_session)
    first_registration = make_enrichment_registration(VISIT_ID)
    second_registration = make_enrichment_registration(
        second_visit_id, instrument=second_instrument
    )
    first_job = await jobs.add_or_get(first_registration)
    second_job = await jobs.add_or_get(second_registration)
    outputs = EnrichmentOutputStore(db_session)
    first_outputs = FakeButlerAdapter().fetch_visit_records(first_registration)
    await outputs.write(first_outputs.visit, first_outputs.detectors, [])
    second_outputs = FakeButlerAdapter().fetch_visit_records(
        second_registration
    )
    await outputs.write(
        second_outputs.visit,
        second_outputs.detectors,
        [
            make_obscore_upsert(
                obs_id=f"obscore-{second_instrument}-{second_visit_id}",
                instrument_name=second_instrument,
                lsst_visit=second_visit_id,
                instrument=second_instrument,
                visitid=second_visit_id,
            )
        ],
    )
    monkeypatch.setattr(enrichment, "DaxObsCoreAdapter", FakeDaxObsCoreAdapter)
    monkeypatch.setattr(enrichment, "ButlerAdapter", FakeButlerAdapter)
    context = {
        "labeled_butler_factory": object(),
        "obscore_config": object(),
        "obscore_dataset_type": "preliminary_visit_image",
        "visit_dataset_type": "visit_table",
        "visit_detector_dataset_type": "visit_detector_table",
        "butler_access_token": SecretStr("worker-token"),
    }

    obscore_store = ObsCoreStore(db_session)
    first_obs_id = f"obscore-{INSTRUMENT}-{VISIT_ID}"
    existing = await obscore_store.upsert(
        make_obscore_upsert(obs_id=first_obs_id, lsst_visit=VISIT_ID)
    )
    assert (existing.instrument, existing.visitid) == (None, None)

    observations[INSTRUMENT, VISIT_ID] = ("i", "i_39", 1.9)
    await enrichment.run_enrichment(context, first_job.id)

    obscore = await obscore_store.get_by_obs_id(first_obs_id)
    assert (obscore.instrument, obscore.visitid) == (INSTRUMENT, VISIT_ID)
    assert obscore.lsst_band == "i"
    async with db_session.begin():
        joined = await db_session.execute(
            text(
                "SELECT o.obs_id, v.instrument, v.visitid, v.band "
                "FROM ivoa.obscore AS o "
                "JOIN visit AS v USING (instrument, visitid)"
            )
        )
        assert set(joined) == {
            (first_obs_id, INSTRUMENT, VISIT_ID, "i"),
            (
                f"obscore-{second_instrument}-{second_visit_id}",
                second_instrument,
                second_visit_id,
                "r",
            ),
        }
    visit_store = VisitStore(db_session)
    first_visit = await visit_store.get_by_visit_id(INSTRUMENT, VISIT_ID)
    second_visit = await visit_store.get_by_visit_id(
        second_instrument, second_visit_id
    )
    assert first_visit.band == "i"
    assert second_visit.band == "r"
    detector_store = VisitDetectorStore(db_session)
    first = await detector_store.get_by_visit_id(INSTRUMENT, VISIT_ID)
    second = await detector_store.get_by_visit_id(
        second_instrument, second_visit_id
    )
    assert len(first) == len(second) == 1
    assert first[0].detectorId == second[0].detectorId == DETECTOR_ID
    assert first[0].seeing == pytest.approx(1.9)
    assert second[0].seeing == pytest.approx(2.0)

    observations[second_instrument, second_visit_id] = ("g", "g_01", 2.1)
    await enrichment.run_enrichment(context, second_job.id)
    first = await detector_store.get_by_visit_id(INSTRUMENT, VISIT_ID)
    second = await detector_store.get_by_visit_id(
        second_instrument, second_visit_id
    )
    assert len(first) == len(second) == 1
    assert first[0].seeing == pytest.approx(1.9)
    assert second[0].seeing == pytest.approx(2.1)


@pytest.mark.asyncio
async def test_worker_cannot_publish_after_purge(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    registration = make_enrichment_registration(VISIT_ID)
    jobs = EnrichmentJobStore(db_session)
    job = await jobs.add_or_get(registration)
    obs_id = str(registration.datasets[0].id)
    finish = EnrichmentJobStore.complete_with_outputs

    async def purge_before_publish(
        store: EnrichmentJobStore,
        job_id: int,
        visit: VisitUpsert,
        detectors: Sequence[VisitDetectorUpsert],
        obscore: Sequence[ObsCoreUpsert],
    ) -> SerializedEnrichmentJob | None:
        assert (await jobs.get(job_id)).phase == EnrichmentJobPhase.EXECUTING
        await jobs.mark_failed(
            job_id, error_code="JobAborted", error_message=""
        )
        await EnrichmentJobService(jobs).purge(job_id)
        replacement = await jobs.add_or_get(registration)
        assert replacement.id != job_id
        return await finish(store, job_id, visit, detectors, obscore)

    class FakeDaxObsCoreAdapter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def iter_visit_records(
            self, registration: VisitRegistration
        ) -> Iterator[ObsCoreUpsert]:
            yield make_obscore_upsert(
                obs_id=obs_id, lsst_visit=registration.visit
            )

    _, visit_dataset, detector_dataset = registration.datasets
    butler = FakeButler(
        {
            visit_dataset.id: ("visit_table", make_visit_table()),
            detector_dataset.id: (
                "visit_detector_table",
                make_visit_detector_table(),
            ),
        }
    )
    monkeypatch.setattr(enrichment, "DaxObsCoreAdapter", FakeDaxObsCoreAdapter)
    monkeypatch.setattr(
        EnrichmentJobStore, "complete_with_outputs", purge_before_publish
    )

    await enrichment.run_enrichment(
        {
            "labeled_butler_factory": FakeButlerFactory(butler),
            "obscore_config": object(),
            "obscore_dataset_type": "preliminary_visit_image",
            "visit_dataset_type": "visit_table",
            "visit_detector_dataset_type": "visit_detector_table",
            "butler_access_token": SecretStr("worker-token"),
        },
        job.id,
    )
    await enrichment.run_enrichment({}, job.id)

    with pytest.raises(UnknownEnrichmentJobError):
        await jobs.get(job.id)
    replacement = await jobs.get_by_instrument_visit(INSTRUMENT, VISIT_ID)
    assert replacement.phase == EnrichmentJobPhase.PENDING
    with pytest.raises(UnknownVisitRecordError):
        await VisitStore(db_session).get_by_visit_id(INSTRUMENT, VISIT_ID)
    assert (
        await VisitDetectorStore(db_session).get_by_visit_id(
            INSTRUMENT, VISIT_ID
        )
        == []
    )
    with pytest.raises(UnknownObsCoreRecordError):
        await ObsCoreStore(db_session).get_by_obs_id(obs_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instrument", "visit"),
    [(SECOND_INSTRUMENT, VISIT_ID), (INSTRUMENT, VISIT_ID + 1)],
)
async def test_worker_rejects_obscore_for_wrong_visit(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    instrument: str,
    visit: int,
) -> None:
    class FakeDaxObsCoreAdapter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def iter_visit_records(
            self, registration: VisitRegistration
        ) -> Iterator[ObsCoreUpsert]:
            yield make_obscore_upsert(
                instrument_name=instrument, lsst_visit=visit
            )

    jobs = EnrichmentJobStore(db_session)
    job = await jobs.add_or_get(make_enrichment_registration(VISIT_ID))
    monkeypatch.setattr(enrichment, "DaxObsCoreAdapter", FakeDaxObsCoreAdapter)

    with pytest.raises(enrichment.ObsCoreVisitMismatchError) as exc:
        await enrichment.run_enrichment(
            {
                "labeled_butler_factory": object(),
                "obscore_config": object(),
                "obscore_dataset_type": "preliminary_visit_image",
                "visit_dataset_type": "visit_table",
                "visit_detector_dataset_type": "visit_detector_table",
                "butler_access_token": SecretStr("worker-token"),
            },
            job.id,
        )

    failed = await jobs.get(job.id)
    assert failed.phase == EnrichmentJobPhase.ERROR
    assert failed.error_code == "ObsCoreVisitMismatchError"
    message = (
        f"ObsCore record {DATASET_ID} has instrument {instrument!r} and visit "
        f"{visit}, expected instrument {INSTRUMENT!r} and visit {VISIT_ID}"
    )
    assert failed.error_message == message

    payload = serialize_result(
        function="run_enrichment",
        args=(job.id,),
        kwargs={},
        job_try=1,
        enqueue_time_ms=1000,
        success=False,
        result=exc.value,
        start_ms=1001,
        finished_ms=1002,
        ref="test-job",
        queue_name=config.arq_queue_name,
        job_id="test-job",
    )
    assert payload is not None
    decoded = deserialize_result(payload)
    assert decoded.success is False
    assert type(decoded.result) is enrichment.ObsCoreVisitMismatchError
    assert str(decoded.result) == message


@pytest.mark.asyncio
async def test_run_enrichment_marks_failed(
    app: FastAPI,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a failing worker job."""

    async def fail(
        job_id: int,
        *,
        session: AsyncSession,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        raise RuntimeError("metadata missing")

    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(
        make_visit_registration(visit=20260327654321)
    )
    await store.mark_queued(created.id)
    monkeypatch.setattr(enrichment, "enrich_visit", fail)

    with capture_logs() as logs:
        with pytest.raises(RuntimeError, match="metadata missing"):
            await enrichment.run_enrichment(
                {"logger": structlog.get_logger("test")}, created.id
            )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == "RuntimeError"
    assert seen.error_message == "metadata missing"
    assert seen.started_at is not None
    assert seen.completed_at is not None
    failure_log = next(
        log for log in logs if log["event"] == "Enrichment job failed"
    )
    assert failure_log["log_level"] == "error"
    assert failure_log["enrichment_job_id"] == created.id
    assert failure_log["job_try"] == 1
    assert failure_log["max_tries"] == config.enrichment_max_tries
    assert failure_log["error_code"] == "RuntimeError"
    assert failure_log["error_message"] == "metadata missing"


@pytest.mark.asyncio
async def test_run_enrichment_marks_failed_on_missing_worker_context(
    app: FastAPI, db_session: AsyncSession
) -> None:
    """Test missing worker context records a specific error code."""
    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(
        make_visit_registration(visit=20260327654321)
    )
    await store.mark_queued(created.id)

    with pytest.raises(
        enrichment.MissingWorkerContextError,
        match="Worker context missing 'butler_access_token'",
    ):
        await enrichment.run_enrichment(
            {"logger": structlog.get_logger("test")}, created.id
        )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == "MissingWorkerContextError"
    assert seen.error_message == "Worker context missing 'butler_access_token'"
    assert seen.started_at is not None
    assert seen.completed_at is not None


@pytest.mark.asyncio
async def test_run_enrichment_marks_failed_on_missing_obscore_dataset(
    app: FastAPI, db_session: AsyncSession
) -> None:
    """Test missing ObsCore datasets record a specific error code."""
    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(
        make_visit_registration(visit=20260327654321)
    )
    await store.mark_queued(created.id)

    with pytest.raises(
        MissingObsCoreDatasetError,
        match="Registration payload does not include difference_image",
    ):
        await enrichment.run_enrichment(
            {
                "logger": structlog.get_logger("test"),
                "labeled_butler_factory": object(),
                "obscore_config": object(),
                "obscore_dataset_type": "difference_image",
                "visit_dataset_type": "visit_table",
                "visit_detector_dataset_type": "visit_detector_table",
                "butler_access_token": SecretStr("worker-token"),
            },
            created.id,
        )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == "MissingObsCoreDatasetError"
    assert seen.error_message == (
        "Registration payload does not include difference_image datasets"
    )
    assert seen.started_at is not None
    assert seen.completed_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("detector_visit_id", "detector_instrument", "error_type"),
    [
        (VISIT_ID + 1, INSTRUMENT, VisitNotFoundInDatasetError),
        (VISIT_ID, None, ButlerDatasetInstrumentError),
        (VISIT_ID, SECOND_INSTRUMENT, ButlerDatasetInstrumentError),
    ],
)
async def test_invalid_visit_dataset_fails_before_writes(
    app: FastAPI,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    detector_visit_id: int,
    detector_instrument: str | None,
    error_type: type[ValueError],
) -> None:
    """Test table validation completes before any database upsert."""

    class FakeDaxObsCoreAdapter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def iter_visit_records(
            self, registration: VisitRegistration
        ) -> Iterator[ObsCoreUpsert]:
            yield make_obscore_upsert(
                obs_id=str(registration.datasets[0].id),
                lsst_visit=registration.visit,
            )

    registration = make_enrichment_registration(VISIT_ID)
    _, visit_dataset, detector_dataset = registration.datasets
    butler = FakeButler(
        {
            visit_dataset.id: ("visit_table", make_visit_table()),
            detector_dataset.id: (
                "visit_detector_table",
                make_visit_detector_table(
                    rows=[{"visitId": detector_visit_id}]
                ),
            ),
        },
        instruments={detector_dataset.id: detector_instrument},
    )
    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(registration)
    await store.mark_queued(created.id)
    monkeypatch.setattr(enrichment, "DaxObsCoreAdapter", FakeDaxObsCoreAdapter)
    with pytest.raises(error_type) as exc_info:
        await enrichment.run_enrichment(
            {
                "logger": structlog.get_logger("test"),
                "labeled_butler_factory": FakeButlerFactory(butler),
                "obscore_config": object(),
                "obscore_dataset_type": "preliminary_visit_image",
                "visit_dataset_type": "visit_table",
                "visit_detector_dataset_type": "visit_detector_table",
                "butler_access_token": SecretStr("worker-token"),
            },
            created.id,
        )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == error_type.__name__
    assert seen.error_message == str(exc_info.value)
    with pytest.raises(UnknownVisitRecordError):
        await VisitStore(db_session).get_by_visit_id(INSTRUMENT, VISIT_ID)
    assert (
        await VisitDetectorStore(db_session).get_by_visit_id(
            INSTRUMENT, VISIT_ID
        )
        == []
    )
    with pytest.raises(UnknownObsCoreRecordError):
        await ObsCoreStore(db_session).get_by_obs_id(
            str(registration.datasets[0].id)
        )


@pytest.mark.asyncio
async def test_run_enrichment_marks_failed_on_duplicate_obscore_batch(
    app: FastAPI, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test duplicate ObsCore batches record a specific error code."""

    class FakeDaxObsCoreAdapter:
        def __init__(
            self,
            *,
            butler_factory: Any,
            butler_label: str,
            config: Any,
            dataset_type: str,
            access_token: str | None = None,
        ) -> None:
            pass

        def iter_visit_records(
            self, registration: VisitRegistration
        ) -> Iterator[ObsCoreUpsert]:
            dataset_id = str(registration.datasets[0].id)
            yield make_obscore_upsert(
                obs_id=dataset_id, lsst_visit=registration.visit
            )
            yield make_obscore_upsert(
                obs_id=dataset_id, lsst_visit=registration.visit
            )

    class FakeButlerAdapter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def fetch_visit_records(
            self, registration: VisitRegistration
        ) -> ButlerVisitRecords:
            return ButlerVisitRecords(
                visit=make_visit_upsert(),
                detectors=[make_visit_detector_upsert()],
            )

    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(
        make_enrichment_registration(visit=VISIT_ID)
    )
    await store.mark_queued(created.id)
    monkeypatch.setattr(enrichment, "DaxObsCoreAdapter", FakeDaxObsCoreAdapter)
    monkeypatch.setattr(enrichment, "ButlerAdapter", FakeButlerAdapter)

    with pytest.raises(DuplicateObsCoreBatchError, match="duplicate obs_id"):
        await enrichment.run_enrichment(
            {
                "logger": structlog.get_logger("test"),
                "labeled_butler_factory": object(),
                "obscore_config": object(),
                "obscore_dataset_type": "preliminary_visit_image",
                "visit_dataset_type": "visit_table",
                "visit_detector_dataset_type": "visit_detector_table",
                "butler_access_token": SecretStr("worker-token"),
            },
            created.id,
        )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == "DuplicateObsCoreBatchError"
    assert seen.error_message == (
        "ObsCore batch contains duplicate obs_id values"
    )
    assert seen.started_at is not None
    assert seen.completed_at is not None
    with pytest.raises(UnknownVisitRecordError):
        await VisitStore(db_session).get_by_visit_id(INSTRUMENT, VISIT_ID)
    detectors = await VisitDetectorStore(db_session).get_by_visit_id(
        INSTRUMENT, VISIT_ID
    )
    assert detectors == []
    with pytest.raises(UnknownObsCoreRecordError):
        await ObsCoreStore(db_session).get_by_obs_id(str(DATASET_ID))


def test_worker_settings_uses_enrichment_max_tries() -> None:
    """Test arq and the worker function share the retry limit."""
    assert WorkerSettings.max_tries == config.enrichment_max_tries


@pytest.mark.asyncio
async def test_worker_startup_initializes_obscore_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test worker startup builds shared ObsCore enrichment resources."""
    seen: dict[str, Any] = {}

    class FakeButlerConfig:
        def __init__(self, path_or_url: str) -> None:
            seen["obscore_config_path"] = path_or_url

    class FakeExporterConfig:
        @classmethod
        def model_validate(cls, value: Any) -> str:
            seen["exporter_config_data"] = value
            return "exporter-config"

    class FakeLabeledButlerFactory:
        def __init__(self, repositories: dict[str, str]) -> None:
            seen["repositories"] = repositories

    async def initialize_db_session(*args: Any, **kwargs: Any) -> None:
        seen["db_session"] = (args, kwargs)

    monkeypatch.setattr(config, "butler_label", "prompt")
    monkeypatch.setattr(config, "butler_repository", Path("/repo/prompt"))
    monkeypatch.setattr(config, "butler_access_token", SecretStr("token"))
    monkeypatch.setattr(config, "obscore_config", Path("/configs/prompt.yaml"))
    monkeypatch.setattr(
        config,
        "obscore_dataset_type",
        "preliminary_visit_image",
    )
    monkeypatch.setattr(config, "visit_dataset_type", "custom_visit")
    monkeypatch.setattr(
        config, "visit_detector_dataset_type", "custom_visit_detector"
    )
    monkeypatch.setattr(
        worker_main, "LabeledButlerFactory", FakeLabeledButlerFactory
    )
    monkeypatch.setattr(worker_main, "ButlerConfig", FakeButlerConfig)
    monkeypatch.setattr(worker_main, "ExporterConfig", FakeExporterConfig)
    monkeypatch.setattr(
        db_session_dependency, "initialize", initialize_db_session
    )
    # Keep startup from replacing the test's structlog capture processors.
    monkeypatch.setattr(
        worker_main, "configure_logging", lambda **kwargs: None
    )
    monkeypatch.setattr(worker_main, "_configure_arq_logging", lambda: None)

    ctx: dict[Any, Any] = {}
    with capture_logs() as logs:
        await worker_main.startup(ctx)

    assert ctx["labeled_butler_factory"].__class__ is FakeLabeledButlerFactory
    assert ctx["obscore_config"] == "exporter-config"
    assert ctx["obscore_dataset_type"] == "preliminary_visit_image"
    assert ctx["visit_dataset_type"] == "custom_visit"
    assert ctx["visit_detector_dataset_type"] == "custom_visit_detector"
    resources_log = next(
        log
        for log in logs
        if log["event"] == "Initialized Butler enrichment resources"
    )
    assert resources_log["visit_dataset_type"] == "custom_visit"
    assert resources_log["visit_detector_dataset_type"] == (
        "custom_visit_detector"
    )
    assert ctx["butler_access_token"].get_secret_value() == "token"
    assert seen["repositories"] == {"prompt": "/repo/prompt"}
    assert seen["obscore_config_path"] == "/configs/prompt.yaml"
    assert seen["exporter_config_data"].__class__ is FakeButlerConfig
    assert seen["db_session"][1]["isolation_level"] == "REPEATABLE READ"


@pytest.mark.asyncio
async def test_worker_startup_requires_obscore_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test worker startup reports all missing ObsCore settings."""
    monkeypatch.setattr(worker_main, "_configure_arq_logging", lambda: None)
    monkeypatch.setattr(config, "butler_repository", None)
    monkeypatch.setattr(config, "butler_access_token", None)
    monkeypatch.setattr(config, "obscore_config", None)

    with pytest.raises(ValidationError) as exc_info:
        await worker_main.startup({})

    error_fields = {
        error["loc"][0] for error in exc_info.value.errors(include_url=False)
    }
    assert error_fields == {
        "butler_repository",
        "butler_access_token",
        "obscore_config",
    }


@pytest.mark.asyncio
async def test_worker_shutdown_removes_obscore_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test worker shutdown clears shared ObsCore worker resources."""
    seen: dict[str, bool] = {}

    async def close_db_session() -> None:
        seen["db_session_closed"] = True

    monkeypatch.setattr(db_session_dependency, "aclose", close_db_session)
    ctx: dict[Any, Any] = {
        "logger": structlog.get_logger("test"),
        "labeled_butler_factory": object(),
        "obscore_config": object(),
        "obscore_dataset_type": "preliminary_visit_image",
        "visit_dataset_type": "custom_visit",
        "visit_detector_dataset_type": "custom_visit_detector",
        "butler_access_token": SecretStr("token"),
    }

    await worker_main.shutdown(ctx)

    assert "labeled_butler_factory" not in ctx
    assert "obscore_config" not in ctx
    assert "obscore_dataset_type" not in ctx
    assert "visit_dataset_type" not in ctx
    assert "visit_detector_dataset_type" not in ctx
    assert "butler_access_token" not in ctx
    assert seen["db_session_closed"] is True


@pytest.mark.asyncio
async def test_run_enrichment_reraises_retry_before_final_attempt(
    app: FastAPI,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test arq Retry is preserved before retries are exhausted."""

    async def retry(
        job_id: int,
        *,
        session: AsyncSession,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        raise Retry

    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(
        make_visit_registration(visit=20260327123456)
    )
    await store.mark_queued(created.id)
    monkeypatch.setattr(enrichment, "enrich_visit", retry)

    with capture_logs() as logs:
        with pytest.raises(Retry):
            await enrichment.run_enrichment(
                {
                    "logger": structlog.get_logger("test"),
                    "job_try": config.enrichment_max_tries - 1,
                },
                created.id,
            )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.EXECUTING
    assert seen.error_code is None
    assert seen.error_message is None
    assert seen.started_at is not None
    assert seen.completed_at is None
    retry_log = next(
        log for log in logs if log["event"] == "Retrying enrichment job"
    )
    assert retry_log["log_level"] == "debug"
    assert retry_log["enrichment_job_id"] == created.id
    assert retry_log["job_try"] == config.enrichment_max_tries - 1
    assert retry_log["max_tries"] == config.enrichment_max_tries


@pytest.mark.asyncio
async def test_run_enrichment_marks_failed_on_final_retry(
    app: FastAPI,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the final arq Retry records durable failure state."""

    async def retry(
        job_id: int,
        *,
        session: AsyncSession,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        raise Retry

    store = EnrichmentJobStore(db_session)
    created = await store.add_or_get(
        make_visit_registration(visit=20260327123456)
    )
    await store.mark_queued(created.id)
    monkeypatch.setattr(enrichment, "enrich_visit", retry)

    with capture_logs() as logs:
        with pytest.raises(
            enrichment.EnrichmentRetriesExhaustedError,
            match="retries exhausted",
        ):
            await enrichment.run_enrichment(
                {
                    "logger": structlog.get_logger("test"),
                    "job_try": config.enrichment_max_tries,
                },
                created.id,
            )

    seen = await store.get(created.id)
    assert seen.phase == EnrichmentJobPhase.ERROR
    assert seen.error_code == "RetriesExhausted"
    assert seen.error_message == (
        f"Enrichment job exhausted {config.enrichment_max_tries} arq attempts"
    )
    assert seen.started_at is not None
    assert seen.completed_at is not None
    exhausted_log = next(
        log for log in logs if log["event"] == "Enrichment retries exhausted"
    )
    assert exhausted_log["log_level"] == "warning"
    assert exhausted_log["enrichment_job_id"] == created.id
    assert exhausted_log["job_try"] == config.enrichment_max_tries
    assert exhausted_log["max_tries"] == config.enrichment_max_tries
