import asyncio
import threading
from importlib import import_module

import pytest
from test_backend import BASE, installed  # noqa: F401

pytest_plugins = ("tests.conftest",)
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(("path", "body", "module", "operation"), [
    ("/chat", {"messages": [{"role": "user", "content": "Compare filaments"}]}, "research", "research_chat"),
    ("/proposals", {"mode": "create"}, "research", "research"),
    ("/agent/intake", {}, "agent_tools", "plan_filament_intake"),
    ("/agent/color-intake", {}, "color_assistance", "color_intake"),
    ("/agent/job-fit", {"required_g": 100}, "agent_inventory", "choose_job_spools"),
    ("/agent/library-health", {}, "agent_inventory", "audit_library"),
    ("/agent/stock", {}, "agent_inventory", "plan_stock"),
])
async def test_disconnect_cancels_interactive_work(installed, monkeypatch, path, body, module, operation):  # noqa: F811
    from app.main import app

    started = asyncio.Event()
    stopped = asyncio.Event()
    disconnect = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr(import_module(f"filabrain.{module}"), operation, pending)
    request = installed.build_request("POST", BASE + path, json=body)
    scope = {
        "type": "http", "http_version": "1.1", "method": request.method, "scheme": request.url.scheme,
        "path": request.url.path, "raw_path": request.url.raw_path, "query_string": request.url.query,
        "headers": [(name.lower(), value) for name, value in request.headers.raw],
        "server": (request.url.host, 443), "client": ("127.0.0.1", 40000),
        "root_path": "",
    }
    stream = request.stream.__aiter__()

    async def receive():
        try:
            data = await anext(stream)
            return {"type": "http.request", "body": data, "more_body": False}
        except StopAsyncIteration:
            await disconnect.wait()
            return {"type": "http.disconnect"}

    sent = []

    async def send(message):
        sent.append(message)

    task = asyncio.create_task(app(scope, receive, send))
    try:
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
        except TimeoutError:
            pytest.fail(f"Interactive work did not start: {sent}")
        disconnect.set()
        await asyncio.wait_for(task, timeout=2)
        assert stopped.is_set()
    finally:
        disconnect.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_supplier_worker_interrupts_blocking_work_on_cancellation():
    from filabrain.sources import _interrupt_supplier, _run_supplier

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    stopped = asyncio.Event()
    interrupt = threading.Event()

    def blocking():
        with _interrupt_supplier(interrupt.set):
            loop.call_soon_threadsafe(started.set)
            assert interrupt.wait(timeout=5)
            loop.call_soon_threadsafe(stopped.set)

    task = asyncio.create_task(_run_supplier(blocking, timeout=5))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(stopped.wait(), timeout=2)
