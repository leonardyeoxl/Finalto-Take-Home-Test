"""EventBus fan-out + drop-oldest back-pressure."""

from __future__ import annotations

import asyncio

import pytest

from app.bus import EventBus


async def _drain_one(sub) -> object:
    return await asyncio.wait_for(sub.__anext__(), timeout=1.0)


@pytest.mark.asyncio
async def test_fan_out_to_multiple_subscribers() -> None:
    bus = EventBus()
    a = bus.subscribe("t")
    b = bus.subscribe("t")
    bus.publish("t", "hello")
    assert await _drain_one(a) == "hello"
    assert await _drain_one(b) == "hello"


@pytest.mark.asyncio
async def test_drop_oldest_when_full() -> None:
    bus = EventBus()
    sub = bus.subscribe("t", maxsize=3)
    for i in range(5):
        bus.publish("t", i)
    # Queue holds last 3 events, two oldest were dropped.
    received = [await _drain_one(sub) for _ in range(3)]
    assert received == [2, 3, 4]
    assert sub.dropped == 2


@pytest.mark.asyncio
async def test_close_unsubscribes() -> None:
    bus = EventBus()
    sub = bus.subscribe("t")
    sub.close()
    bus.publish("t", "ignored")
    # No exception raised; the closed sub did not receive the publish.
    assert sub.queue.empty()
