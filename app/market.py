"""Mock market-data streamer.

One async task per instrument advances a mid price via geometric Brownian
motion at ``TICK_HZ`` and publishes ``Tick`` events. Bid/ask are derived from
the configured spread.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass

import numpy as np

from .bus import EventBus
from .config import AppConfig, InstrumentConfig

# We use a single shared time-step in seconds to scale annualised vol.
_SECONDS_PER_YEAR = 365.0 * 24.0 * 3600.0


@dataclass(frozen=True)
class Tick:
    symbol: str
    bid: float
    ask: float
    mid: float
    ts: float


class _Instrument:
    """Live state of one instrument (mid price + RNG)."""

    __slots__ = ("cfg", "mid", "rng", "_step_sigma", "_half_spread_bps")

    def __init__(self, cfg: InstrumentConfig, dt: float, rng: np.random.Generator) -> None:
        self.cfg = cfg
        self.mid = cfg.start_price
        self.rng = rng
        # Per-tick std-dev of log returns: vol * sqrt(dt / year).
        self._step_sigma = cfg.annual_vol * math.sqrt(dt / _SECONDS_PER_YEAR)
        self._half_spread_bps = cfg.spread_bps / 2.0 / 10_000.0

    def step(self) -> Tick:
        # Drift-free GBM step. mid *= exp(sigma * Z).
        z = float(self.rng.standard_normal())
        self.mid = self.mid * math.exp(self._step_sigma * z)
        half = self.mid * self._half_spread_bps
        return Tick(
            symbol=self.cfg.symbol,
            bid=self.mid - half,
            ask=self.mid + half,
            mid=self.mid,
            ts=time.time(),
        )


class MarketSimulator:
    """Runs N instruments concurrently, publishing ticks onto the bus.

    Also maintains a ``latest`` dict so the client simulator can read current
    prices without subscribing to every tick (cheaper at scale).
    """

    TOPIC = "tick"

    def __init__(self, cfg: AppConfig, bus: EventBus, rng: np.random.Generator) -> None:
        self._cfg = cfg
        self._bus = bus
        self._dt = cfg.tick_dt
        self._instruments = [
            _Instrument(i, self._dt, np.random.default_rng(rng.integers(0, 2**63 - 1)))
            for i in cfg.instruments
        ]
        self.latest: dict[str, Tick] = {}
        self._tasks: list[asyncio.Task[None]] = []

    async def _run_one(self, inst: _Instrument) -> None:
        # Tight loop with asyncio.sleep — yields to other tasks each tick.
        # Instruments are slightly phase-shifted so they don't all fire
        # on the same scheduler tick.
        await asyncio.sleep(self._dt * float(self._instruments.index(inst)) / max(1, len(self._instruments)))
        while True:
            tick = inst.step()
            self.latest[tick.symbol] = tick
            self._bus.publish(self.TOPIC, tick)
            await asyncio.sleep(self._dt)

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        for inst in self._instruments:
            self._tasks.append(loop.create_task(self._run_one(inst), name=f"market:{inst.cfg.symbol}"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
