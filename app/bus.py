"""Tiny in-memory async pub/sub bus.

The bus is the only coupling between producers (market sim, client sim) and
consumers (risk engine, snapshotter, WS endpoint). Each subscription gets its
own bounded ``asyncio.Queue``; on overflow we drop the oldest event so a slow
consumer cannot back up a fast producer. The snapshot pipeline is the
authoritative path to the browser, so dropping a tick is harmless — the next
snapshot still reflects the latest state.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, AsyncIterator


class Subscription:
    """An active subscription. Async-iterate to consume events."""

    def __init__(self, bus: "EventBus", topic: str, maxsize: int) -> None:
        self._bus = bus
        self._topic = topic
        self.queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=maxsize)
        self._closed = False
        self.dropped = 0  # how many events were dropped due to back-pressure

    def __aiter__(self) -> AsyncIterator[Any]:
        return self

    async def __anext__(self) -> Any:
        if self._closed and self.queue.empty():
            raise StopAsyncIteration
        return await self.queue.get()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus._unsubscribe(self._topic, self)


class EventBus:
    """Topic-based fan-out. Single event loop only — not thread-safe."""

    def __init__(self) -> None:
        self._subs: dict[str, list[Subscription]] = defaultdict(list)

    def subscribe(self, topic: str, maxsize: int = 1024) -> Subscription:
        sub = Subscription(self, topic, maxsize)
        self._subs[topic].append(sub)
        return sub

    def _unsubscribe(self, topic: str, sub: Subscription) -> None:
        if sub in self._subs.get(topic, ()):
            self._subs[topic].remove(sub)

    def publish(self, topic: str, event: Any) -> None:
        """Fan event out to all current subscribers; drop oldest on overflow.

        Synchronous on purpose: producers stay non-blocking, and queue puts
        never await — overflow is handled by evicting the oldest item.
        """

        for sub in self._subs.get(topic, ()):
            q = sub.queue
            if q.full():
                try:
                    q.get_nowait()           # evict oldest
                except asyncio.QueueEmpty:   # pragma: no cover - race with consumer
                    pass
                sub.dropped += 1
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:        # pragma: no cover - extremely unlikely
                sub.dropped += 1
