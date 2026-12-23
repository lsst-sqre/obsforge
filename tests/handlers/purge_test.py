"""HTTP tests for purging a terminal enrichment job."""

import asyncio

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from obsforge.exceptions import UnknownVisitRecordError
from obsforge.models import VisitDataset
from obsforge.schema import EnrichmentJob, EnrichmentJobPhase, ObsCore
from obsforge.storage import (
    EnrichmentJobStore,
    EnrichmentOutputStore,
    EnrichmentQueueStore,
    ObsCoreStore,
    VisitDetectorStore,
    VisitStore,
)
from tests.support.obscore import SECOND_DATASET_ID, make_obscore_upsert
from tests.support.registration import make_visit_registration
from tests.support.visit import (
    DETECTOR_ID,
    INSTRUMENT,
    SECOND_DETECTOR_ID,
    SECOND_INSTRUMENT,
    VISIT_ID,
    make_visit_detector_upsert,
    make_visit_upsert,
)


async def write_outputs(
    session: AsyncSession, instrument: str, visit: int
) -> None:
    detectors = [DETECTOR_ID, SECOND_DETECTOR_ID]
    await EnrichmentOutputStore(session).write(
        make_visit_upsert(instrument=instrument, visitId=visit, visit=visit),
        [
            make_visit_detector_upsert(
                instrument=instrument,
                visitId=visit,
                detectorId=detector,
                detector=detector,
            )
            for detector in detectors
        ],
        [
            make_obscore_upsert(
                obs_id=f"{instrument}-{visit}-{detector}",
                instrument_name=instrument,
                lsst_visit=visit,
                lsst_detector=detector,
                instrument=instrument,
                visitid=visit,
            )
            for detector in detectors
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "has_outputs"),
    [
        (EnrichmentJobPhase.COMPLETED, True),
        (EnrichmentJobPhase.ERROR, True),
        (EnrichmentJobPhase.ERROR, False),
    ],
)
async def test_purge_terminal_job(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    phase: EnrichmentJobPhase,
    *,
    has_outputs: bool,
) -> None:
    jobs = EnrichmentJobStore(db_session)
    registration = make_visit_registration(visit=VISIT_ID)
    job = await jobs.add_or_get(registration)
    if has_outputs:
        await write_outputs(db_session, INSTRUMENT, VISIT_ID)
    if phase == EnrichmentJobPhase.COMPLETED:
        await jobs.mark_executing(job.id)
        await jobs.mark_completed(job.id)
    else:
        await jobs.mark_failed(job.id, error_code="Test", error_message="")
        corrected = registration.model_copy(
            update={
                "datasets": [
                    VisitDataset(
                        dataset_type=registration.datasets[0].dataset_type,
                        id=SECOND_DATASET_ID,
                    )
                ]
            }
        )
        assert (await jobs.add_or_get(corrected)).id == job.id
        await jobs.mark_failed(job.id, error_code="Retry", error_message="")

    neighbors = [(INSTRUMENT, VISIT_ID + 1), (SECOND_INSTRUMENT, VISIT_ID)]
    for instrument, visit in neighbors:
        await write_outputs(db_session, instrument, visit)
    obscore = ObsCoreStore(db_session)
    unlinked = await obscore.upsert(
        make_obscore_upsert(instrument_name=INSTRUMENT, lsst_visit=VISIT_ID)
    )

    async def unexpected_queue_call(*args: object, **kwargs: object) -> None:
        pytest.fail("Purge must not use the queue")

    monkeypatch.setattr(EnrichmentQueueStore, "abort", unexpected_queue_call)
    monkeypatch.setattr(EnrichmentQueueStore, "status", unexpected_queue_call)
    monkeypatch.setattr(
        EnrichmentQueueStore, "succeeded", unexpected_queue_call
    )

    url = f"/obsforge/jobs/{job.id}"
    response = await client.delete(url, params={"purge": "true"})

    assert response.status_code == 204
    assert response.content == b""
    assert (await client.get(url)).status_code == 404
    repeated = await client.delete(url, params={"purge": "true"})
    assert repeated.status_code == 404
    assert repeated.json()["detail"][0]["type"] == "unknown_enrichment_job"

    async with db_session.begin():
        visit_rows = await db_session.execute(
            select(ObsCore.instrument, ObsCore.visitid).where(
                ObsCore.instrument.is_not(None)
            )
        )
        assert sorted(visit_rows.all()) == sorted(neighbors * 2)
    assert await obscore.get_by_obs_id(unlinked.obs_id) == unlinked
    assert (
        await VisitDetectorStore(db_session).get_by_visit_id(
            INSTRUMENT, VISIT_ID
        )
        == []
    )
    with pytest.raises(UnknownVisitRecordError):
        await VisitStore(db_session).get_by_visit_id(INSTRUMENT, VISIT_ID)
    for instrument, visit in neighbors:
        await VisitStore(db_session).get_by_visit_id(instrument, visit)
        assert (
            len(
                await VisitDetectorStore(db_session).get_by_visit_id(
                    instrument, visit
                )
            )
            == 2
        )
    async with db_session.begin():
        assert await db_session.get(EnrichmentJob, job.id) is None
    assert (await jobs.add_or_get(registration)).id != job.id


@pytest.mark.asyncio
async def test_purge_rolls_back(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = EnrichmentJobStore(db_session)
    job = await jobs.add_or_get(make_visit_registration(visit=VISIT_ID))
    await jobs.mark_failed(job.id, error_code="Test", error_message="")
    await write_outputs(db_session, INSTRUMENT, VISIT_ID)
    delete_outputs = EnrichmentOutputStore.delete_in_transaction

    async def fail_after_delete(
        store: EnrichmentOutputStore, *, instrument: str, visit_id: int
    ) -> None:
        await delete_outputs(store, instrument=instrument, visit_id=visit_id)
        raise RuntimeError("purge failed")

    monkeypatch.setattr(
        EnrichmentOutputStore, "delete_in_transaction", fail_after_delete
    )
    with pytest.raises(RuntimeError, match="purge failed"):
        await client.delete(f"/obsforge/jobs/{job.id}?purge=true")

    assert (await jobs.get(job.id)).phase == EnrichmentJobPhase.ERROR
    await VisitStore(db_session).get_by_visit_id(INSTRUMENT, VISIT_ID)
    detectors = await VisitDetectorStore(db_session).get_by_visit_id(
        INSTRUMENT, VISIT_ID
    )
    assert len(detectors) == 2
    async with db_session.begin():
        assert len((await db_session.scalars(select(ObsCore))).all()) == 2


@pytest.mark.asyncio
async def test_concurrent_purges(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    jobs = EnrichmentJobStore(db_session)
    job = await jobs.add_or_get(make_visit_registration(visit=VISIT_ID))
    await jobs.mark_failed(job.id, error_code="Test", error_message="")
    await write_outputs(db_session, INSTRUMENT, VISIT_ID)
    url = f"/obsforge/jobs/{job.id}?purge=true"

    first, second = await asyncio.gather(
        client.delete(url), client.delete(url)
    )

    assert sorted([first.status_code, second.status_code]) == [204, 404]


@pytest.mark.asyncio
@pytest.mark.parametrize("purge_first", [True, False])
async def test_purge_races_corrected_registration(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    purge_first: bool,
) -> None:
    jobs = EnrichmentJobStore(db_session)
    registration = make_visit_registration(visit=VISIT_ID)
    job = await jobs.add_or_get(registration)
    await jobs.mark_failed(job.id, error_code="Test", error_message="")
    await write_outputs(db_session, INSTRUMENT, VISIT_ID)
    first_locked = asyncio.Event()
    second_attempting = asyncio.Event()
    get_by_id = EnrichmentJobStore._get_by_id
    get_by_visit = EnrichmentJobStore._get_by_instrument_visit

    async def lock_for_purge(
        store: EnrichmentJobStore, job_id: int, *, for_update: bool = False
    ) -> EnrichmentJob:
        if for_update and not purge_first:
            second_attempting.set()
        locked = await get_by_id(store, job_id, for_update=for_update)
        if for_update and purge_first:
            first_locked.set()
            await second_attempting.wait()
        return locked

    async def lock_for_registration(
        store: EnrichmentJobStore,
        instrument: str,
        visit: int,
        *,
        for_update: bool = False,
    ) -> EnrichmentJob:
        if for_update and purge_first:
            second_attempting.set()
        locked = await get_by_visit(
            store, instrument, visit, for_update=for_update
        )
        if for_update and not purge_first:
            first_locked.set()
            await second_attempting.wait()
        return locked

    monkeypatch.setattr(EnrichmentJobStore, "_get_by_id", lock_for_purge)
    monkeypatch.setattr(
        EnrichmentJobStore, "_get_by_instrument_visit", lock_for_registration
    )
    purge_url = f"/obsforge/jobs/{job.id}?purge=true"
    corrected = registration.model_copy(
        update={"day_obs": registration.day_obs + 1}
    )

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        if purge_first:
            purge_task = tasks.create_task(client.delete(purge_url))
            await first_locked.wait()
        registration_task = tasks.create_task(
            client.post(
                "/obsforge/register", json=corrected.model_dump(mode="json")
            )
        )
        if not purge_first:
            await first_locked.wait()
            purge_task = tasks.create_task(client.delete(purge_url))

    purged = purge_task.result()
    registered = registration_task.result()
    assert registered.status_code == 202
    assert registered.json()["day_obs"] == corrected.day_obs
    detectors = await VisitDetectorStore(db_session).get_by_visit_id(
        INSTRUMENT, VISIT_ID
    )
    if purge_first:
        assert purged.status_code == 204
        assert registered.json()["id"] != job.id
        assert detectors == []
    else:
        assert purged.status_code == 409
        assert registered.json()["id"] == job.id
        assert len(detectors) == 2
