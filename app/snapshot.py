"""Snapshotter: builds a compact dashboard payload at SNAPSHOT_HZ.

Decoupling the broadcast frequency from the tick rate is the main
back-pressure / scalability lever. Producers can fire at 100 Hz internally;
the wire payload only flows at ``SNAPSHOT_HZ``, sized O(instruments + clients).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

from .bus import EventBus
from .config import AppConfig
from .risk import RiskEngine


class Snapshotter:
    """Periodically builds and publishes a snapshot of the book state.

    Also keeps a bounded in-memory ring of P&L points so a browser that
    connects late can render a meaningful chart immediately.
    """

    TOPIC = "snapshot"

    def __init__(self, cfg: AppConfig, bus: EventBus, risk: RiskEngine) -> None:
        self._cfg = cfg
        self._bus = bus
        self._risk = risk
        self._dt = cfg.snapshot_dt
        history_points = max(1, int(cfg.pnl_history_seconds * cfg.snapshot_hz))
        self.pnl_history: deque[dict[str, float]] = deque(maxlen=history_points)
        self._task: asyncio.Task[None] | None = None
        self._instrument_cfg = {i.symbol: i for i in cfg.instruments}

    def _round_price(self, symbol: str, value: float) -> float:
        import math
        cfg = self._instrument_cfg.get(symbol)
        if cfg is None or cfg.tick_size <= 0:
            return value
        # Decimals = ceil of -log10(tick_size). 0.5 → 1, 0.01 → 2, 0.00001 → 5.
        decimals = max(0, -math.floor(math.log10(cfg.tick_size)))
        return round(value, decimals)

    def build(self) -> dict[str, Any]:
        now = time.time()
        instruments_payload: list[dict[str, Any]] = []
        for st in self._risk.instruments():
            unrl = st.unrealized()
            instruments_payload.append({
                "symbol": st.symbol,
                "mid": self._round_price(st.symbol, st.last_mid),
                "position": st.position,
                "avg_price": self._round_price(st.symbol, st.avg_price) if st.position else 0.0,
                "unrealized": unrl,
                "realized": st.realized_pnl,
                "monetization": st.monetization,
                "total": st.realized_pnl + st.monetization + unrl,
            })

        clients_payload: list[dict[str, Any]] = []
        for cs in self._risk.clients():
            clients_payload.append({
                "name": cs.name,
                "monetization": cs.monetization,
                "realized_attribution": cs.realized_attribution,
                "yield": cs.yield_value(),
                "volume_notional": cs.volume_notional,
                "trades": cs.trades,
            })

        totals = self._risk.totals()
        pnl_point = {
            "ts": now,
            "pnl": totals["pnl"],
            "monetization": totals["monetization"],
            "inventory": totals["inventory"],
        }
        return {
            "ts": now,
            "instruments": instruments_payload,
            "clients": clients_payload,
            "totals": totals,
            "pnl_point": pnl_point,
        }

    async def _run(self) -> None:
        # Aim for steady cadence regardless of how long build() takes.
        loop = asyncio.get_running_loop()
        next_t = loop.time()
        while True:
            snap = self.build()
            self.pnl_history.append(snap["pnl_point"])
            self._bus.publish(self.TOPIC, snap)
            next_t += self._dt
            sleep_for = next_t - loop.time()
            if sleep_for < 0:
                # Fell behind — skip ahead rather than burning CPU catching up.
                next_t = loop.time()
                sleep_for = 0
            await asyncio.sleep(sleep_for)

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._task = loop.create_task(self._run(), name="snapshotter")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
