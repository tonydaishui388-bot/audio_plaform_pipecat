"""Bounded, non-blocking WebSocket ingest transport.

``publish`` only calls ``Queue.put_nowait``. A full queue increments
``dropped_telemetry`` and returns. Connect, send, and reconnect failures stay
inside the background task.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Awaitable, Callable

logger = logging.getLogger("pipecat_observatory_sdk.transport")

DEFAULT_QUEUE_SIZE = 2048
ConnectFn = Callable[[str], Awaitable[object]]


def _json_default(value: object):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    return str(value)


def dumps_event(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=_json_default)


class IngestTransport:
    """Background sender with a bounded queue, drop-on-overflow, and reconnect."""

    def __init__(
        self,
        url: str,
        *,
        maxsize: int = DEFAULT_QUEUE_SIZE,
        connect: ConnectFn | None = None,
        backoff_initial: float = 0.5,
        backoff_max: float = 10.0,
    ):
        self.url = url
        self.maxsize = maxsize
        self.dropped_telemetry = 0
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._connect = connect or _default_connect
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._retry_event: dict | None = None
        self._task: asyncio.Task | None = None
        self._stopped = False

    def publish(self, event: dict) -> bool:
        """Enqueue one event without waiting. Never raises."""
        try:
            self.ensure_started()
            self._queue.put_nowait(event)
            return True
        except asyncio.QueueFull:
            self.dropped_telemetry += 1
            return False
        except Exception:
            logger.debug("observatory publish failed", exc_info=True)
            self.dropped_telemetry += 1
            return False

    def ensure_started(self) -> None:
        if self._stopped:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._run(), name="observatory-ingest")

    def buffered_events(self) -> list[dict]:
        """Snapshot events accepted into the queue and not yet acknowledged."""
        pending = list(self._queue._queue)  # noqa: SLF001 — snapshot of the bounded buffer
        if self._retry_event is not None:
            return [self._retry_event, *pending]
        return pending

    def stop_nowait(self) -> None:
        self._stopped = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def aclose(self) -> None:
        self._stopped = True
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        if task is asyncio.current_task():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return
        except Exception:
            logger.debug("observatory sender stopped with an error", exc_info=True)

    async def _run(self) -> None:
        backoff = self._backoff_initial
        while not self._stopped:
            connection = None
            try:
                connection = await self._connect(self.url)
                backoff = self._backoff_initial
                while not self._stopped:
                    event = await self._next_event()
                    if event is None:
                        continue
                    try:
                        payload = dumps_event(event)
                    except Exception:
                        logger.debug("observatory event was not serializable", exc_info=True)
                        self._retry_event = None
                        self.dropped_telemetry += 1
                        continue
                    try:
                        send = getattr(connection, "send")
                        result = send(payload)
                        if inspect.isawaitable(result):
                            await result
                    except asyncio.CancelledError:
                        self._retry_event = event
                        raise
                    except Exception:
                        self._retry_event = event
                        raise
                    self._retry_event = None
            except asyncio.CancelledError:
                raise
            except Exception:
                if self._stopped:
                    break
                logger.debug("observatory ingest disconnected; retrying", exc_info=True)
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    raise
                backoff = min(self._backoff_max, backoff * 2)
            finally:
                await _close_quietly(connection)

    async def _next_event(self) -> dict | None:
        if self._retry_event is not None:
            return self._retry_event
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=0.25)
        except asyncio.TimeoutError:
            return None


async def _default_connect(url: str):
    import websockets

    return await websockets.connect(url, open_timeout=5, close_timeout=2, max_size=2**20)


async def _close_quietly(connection: object | None) -> None:
    if connection is None:
        return
    close = getattr(connection, "close", None)
    if close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception:
        return
