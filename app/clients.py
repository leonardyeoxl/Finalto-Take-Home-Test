"""Mock client trading simulator.

Each client is an async task with Poisson-arrival trades. On firing, the
client picks an instrument by its preference weights, picks a side using a
small directional bias, and submits a trade at the current bid (sell) or
ask (buy). Sizes are log-normally distributed around the client's base size.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Literal

import numpy as np

from .bus import EventBus
from .config import AppConfig, ClientConfig
from .market import MarketSimulator


Side = Literal["buy", "sell"]


@dataclass(frozen=True)
class Trade:
    client: str
    symbol: str
    side: Side
    qty: float            # always positive, in instrument units (lots / coins / oz)
    price: float          # actual fill price (bid for sell, ask for buy)
    mid_at_trade: float
    ts: float


class _Client:
    __slots__ = ("cfg", "rng", "_lambda_per_sec", "_symbols", "_weights")

    def __init__(self, cfg: ClientConfig, market: MarketSimulator, rng: np.random.Generator) -> None:
        self.cfg = cfg
        self.rng = rng
        self._lambda_per_sec = cfg.trades_per_minute / 60.0
        # Restrict to symbols that actually exist in this run.
        avail = [i.cfg.symbol for i in market._instruments]
        self._symbols = [s for s in avail if s in cfg.instrument_weights] or avail
        self._weights = np.array(
            [cfg.instrument_weights.get(s, 1.0) for s in self._symbols], dtype=float
        )
        self._weights /= self._weights.sum()

    def _next_sleep(self) -> float:
        # Exponential inter-arrival times for Poisson process.
        return float(self.rng.exponential(1.0 / max(self._lambda_per_sec, 1e-6)))

    def _decide(self, market: MarketSimulator) -> Trade | None:
        if not market.latest:
            return None
        idx = int(self.rng.choice(len(self._symbols), p=self._weights))
        symbol = self._symbols[idx]
        tick = market.latest.get(symbol)
        if tick is None:
            return None
        # Buy probability nudged by the client's directional bias.
        buy_prob = max(0.0, min(1.0, 0.5 + self.cfg.directional_bias))
        side: Side = "buy" if self.rng.random() < buy_prob else "sell"
        # Treat base_size as a USD notional intent and convert to instrument
        # units at the live mid. This keeps position magnitudes sensible
        # across very different price scales (FX vs gold vs BTC).
        size_mult = float(np.exp(self.rng.normal(0.0, 0.4)))
        notional_usd = max(self.cfg.base_size * 0.1, self.cfg.base_size * size_mult)
        qty = notional_usd / tick.mid
        price = tick.ask if side == "buy" else tick.bid
        return Trade(
            client=self.cfg.name,
            symbol=symbol,
            side=side,
            qty=qty,
            price=price,
            mid_at_trade=tick.mid,
            ts=time.time(),
        )


class ClientSimulator:
    TOPIC = "trade"

    def __init__(self, cfg: AppConfig, bus: EventBus, market: MarketSimulator, rng: np.random.Generator) -> None:
        self._cfg = cfg
        self._bus = bus
        self._market = market
        self._clients = [
            _Client(c, market, np.random.default_rng(rng.integers(0, 2**63 - 1)))
            for c in cfg.clients
        ]
        self._tasks: list[asyncio.Task[None]] = []

    async def _run_one(self, client: _Client) -> None:
        # Initial random delay so clients don't all fire simultaneously at startup.
        await asyncio.sleep(float(client.rng.uniform(0.0, 1.0)))
        while True:
            await asyncio.sleep(client._next_sleep())
            trade = client._decide(self._market)
            if trade is not None:
                self._bus.publish(self.TOPIC, trade)

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        for c in self._clients:
            self._tasks.append(loop.create_task(self._run_one(c), name=f"client:{c.cfg.name}"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
