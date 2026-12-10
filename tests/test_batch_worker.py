import asyncio

import pytest
import pytest_asyncio
from app.models import Base, Filament, Manufacturer
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_backend import BASE, installed

__all__ = ["installed"]
pytest_plugins = ("tests.conftest",)
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def db_engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch-worker.db'}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def batch_worker(installed, monkeypatch):
    # The host reimports the plugin on mount. Patch the loaded copy.
    from filabrain import batch_api, batch_worker

    monkeypatch.setattr(batch_api, "start_worker", lambda _app: None)
    return batch_worker


async def create_batches(installed, db_session, *modes):
    maker = Manufacturer(name="Batch worker fixture")
    filament = Filament(manufacturer=maker, designation="Fixture PLA", material_type="PLA", diameter_mm=1.75)
    db_session.add(filament)
    await db_session.commit()
    batches = []
    for mode in modes:
        response = await installed.post(f"{BASE}/batches", json={"mode": mode, "filament_ids": [filament.id]})
        assert response.is_success, response.text
        batches.append(f"{BASE}/batches/{response.json()['id']}")
    return batches


async def test_worker_releases_canceled_research_before_renewal(
    installed, db_engine, db_session, batch_worker, monkeypatch,
):
    first, second = await create_batches(installed, db_session, "fill", "fill")
    source_started = asyncio.Event()
    source_stopped = asyncio.Event()

    async def propose(*_args, **_kwargs):
        if not source_started.is_set():
            source_started.set()
            try:
                await asyncio.Future()
            finally:
                source_stopped.set()
        return {"proposals": [], "issues": []}

    monkeypatch.setattr(batch_worker, "batch_proposal", propose)
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)

    async def run_worker():
        assert await batch_worker.run_next_batch_item(sessions)
        assert await batch_worker.run_next_batch_item(sessions)

    task = asyncio.create_task(run_worker())
    try:
        await asyncio.wait_for(source_started.wait(), timeout=3)
        response = await installed.post(f"{first}/cancel")
        assert response.is_success, response.text
        await asyncio.wait_for(task, timeout=5)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert source_stopped.is_set()
    [canceled] = (await installed.get(first)).json()["items"]
    [following] = (await installed.get(second)).json()["items"]
    assert canceled["status"] == "canceled"
    assert following["status"] == "no_change"


@pytest.mark.parametrize(("mode", "has_reference", "status"), [
    ("fill", False, "failed"),
    ("colors", False, "failed"),
    ("colors", True, "no_change"),
])
async def test_worker_preserves_rate_limit_and_review_status(
    installed, db_engine, db_session, batch_worker, monkeypatch, mode, has_reference, status,
):
    [path] = await create_batches(installed, db_session, mode)
    issues = [{"code": "supplier_rate_limited", "source": "Manufacturer"}]
    if has_reference:
        issues.append({"code": "manufacturer_color_reference", "name": "RAL 3020", "url": "https://maker.example/red"})

    async def propose(*_args, **_kwargs):
        return {"proposals": [], "issues": issues}

    monkeypatch.setattr(batch_worker, "batch_proposal", propose)
    assert await batch_worker.run_next_batch_item(async_sessionmaker(db_engine, expire_on_commit=False))
    [item] = (await installed.get(path)).json()["items"]
    assert item["issues"] == issues
    assert item["status"] == status
