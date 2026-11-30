"""Tests for mocked arq queue integration."""

from unittest.mock import AsyncMock

import pytest
from arq.jobs import DeserializationError
from httpx import AsyncClient
from safir.arq import ArqMode, MockArqQueue
from safir.dependencies.arq import arq_dependency
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs

from obsforge.config import config
from obsforge.schema import EnrichmentJobPhase
from obsforge.storage import EnrichmentJobStore

pytestmark = pytest.mark.skipif(
    config.arq_mode != ArqMode.test, reason="requires mocked arq mode"
)


def make_payload(visit: int) -> dict[str, object]:
    return {
        "instrument": "LSSTCam",
        "day_obs": 20260327,
        "visit": visit,
        "datasets": [
            {
                "dataset_type": "preliminary_visit_image",
                "id": "019ba0a6-0173-765f-bf27-56884ff9342a",
            }
        ],
        "timespan": {
            "begin": "2026-03-27T08:15:10Z",
            "end": "2026-03-27T08:15:45Z",
        },
    }


@pytest.mark.asyncio
async def test_mock_arq_queue_status_overlay(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Test mocked arq state is reflected in job status responses."""
    arq_queue = await arq_dependency()
    assert isinstance(arq_queue, MockArqQueue)
    response = await client.post(
        "/obsforge/register", json=make_payload(20260327123456)
    )
    job_id = response.json()["id"]
    store = EnrichmentJobStore(db_session)
    job = await store.get_internal(job_id)
    assert job.arq_job_id is not None

    await arq_queue.set_in_progress(job.arq_job_id)
    response = await client.get(f"/obsforge/jobs/{job_id}")

    assert response.status_code == 200
    assert response.json()["phase"] == "EXECUTING"

    await arq_queue.set_complete(job.arq_job_id, result={"ok": True})
    response = await client.get(f"/obsforge/jobs/{job_id}")

    assert response.status_code == 200
    assert response.json()["phase"] == "COMPLETED"

    response = await client.delete(f"/obsforge/jobs/{job_id}?purge=true")

    assert response.status_code == 409
    assert response.json()["detail"][0]["type"] == (
        "enrichment_job_not_purgeable"
    )
    assert (await store.get(job_id)).phase.value == "QUEUED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "arq_lookup"),
    [
        (EnrichmentJobPhase.COMPLETED, "get_job_metadata"),
        (EnrichmentJobPhase.ERROR, "get_job_metadata"),
        (EnrichmentJobPhase.QUEUED, "get_job_metadata"),
        (EnrichmentJobPhase.QUEUED, "get_job_result"),
    ],
)
async def test_get_job_with_unreadable_arq_data(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    phase: EnrichmentJobPhase,
    arq_lookup: str,
) -> None:
    arq_queue = await arq_dependency()
    assert isinstance(arq_queue, MockArqQueue)
    response = await client.post(
        "/obsforge/register", json=make_payload(20260327123456)
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    store = EnrichmentJobStore(db_session)
    job = await store.get_internal(job_id)
    assert job.arq_job_id is not None

    if phase == EnrichmentJobPhase.COMPLETED:
        await store.mark_executing(job_id)
        await store.mark_completed(job_id)
    elif phase == EnrichmentJobPhase.ERROR:
        await store.mark_failed(
            job_id,
            error_code="ObsCoreVisitMismatchError",
            error_message="ObsCore record belongs to a different visit",
        )
    if arq_lookup == "get_job_result":
        await arq_queue.set_complete(job.arq_job_id, result={"ok": True})

    lookup = AsyncMock(side_effect=DeserializationError("unreadable result"))
    monkeypatch.setattr(arq_queue, arq_lookup, lookup)
    stored = await store.get(job_id)

    with capture_logs() as logs:
        response = await client.get(f"/obsforge/jobs/{job_id}")

    assert response.status_code == 200
    assert response.json() == stored.model_dump(mode="json")
    assert response.json()["phase"] == phase.value
    if phase == EnrichmentJobPhase.QUEUED:
        lookup.assert_awaited_once_with(
            job.arq_job_id, queue_name=config.arq_queue_name
        )
        [warning] = [log for log in logs if log["log_level"] == "warning"]
        assert warning["arq_job_id"] == job.arq_job_id
        assert warning["arq_queue_name"] == config.arq_queue_name
    else:
        lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_mock_arq_queue_abort(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Test aborting a mocked arq job."""
    response = await client.post(
        "/obsforge/register", json=make_payload(20260327654321)
    )
    job_id = response.json()["id"]
    store = EnrichmentJobStore(db_session)
    job = await store.get_internal(job_id)
    assert job.arq_job_id is not None

    response = await client.delete(f"/obsforge/jobs/{job_id}")

    assert response.status_code == 204
    seen = await store.get(job_id)
    assert seen.phase.value == "ERROR"
    assert seen.error_code == "JobAborted"

    response = await client.delete(f"/obsforge/jobs/{job_id}")

    assert response.status_code == 404
    assert response.json()["detail"] == "Queued job not found"
    assert (await store.get(job_id)).error_code == "JobAborted"
