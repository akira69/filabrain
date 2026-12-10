"""Cancel interactive requests when their client disconnects."""
import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

from fastapi import HTTPException, Request

T = TypeVar("T")


async def while_connected(request: Request, work: Coroutine[Any, Any, T]) -> T:
    # FastAPI has already read the body when the endpoint starts.
    async def wait_for_disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    operation = asyncio.create_task(work)
    disconnect = asyncio.create_task(wait_for_disconnect())
    try:
        done, _ = await asyncio.wait((operation, disconnect), return_when=asyncio.FIRST_COMPLETED)
        if operation in done:
            return await operation
        await disconnect
        raise HTTPException(499, "Client disconnected")
    finally:
        operation.cancel()
        disconnect.cancel()
        # Let the operation close its clients and release the session before the endpoint exits.
        await asyncio.gather(operation, disconnect, return_exceptions=True)
