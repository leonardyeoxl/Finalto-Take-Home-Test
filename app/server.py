"""FastAPI server: lifespan starts the simulation, WS streams snapshots."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .bus import EventBus
from .clients import ClientSimulator, Trade
from .config import AppConfig, load_config
from .market import MarketSimulator, Tick
from .risk import RiskEngine
from .snapshot import Snapshotter

log = logging.getLogger("finalto.server")

STATIC_DIR = Path(__file__).parent / "static"


class Engine:
    """Owns every long-lived object for the lifetime of the process."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        seed = cfg.seed if cfg.seed is not None else None
        self.rng = np.random.default_rng(seed)
        self.bus = EventBus()
        self.market = MarketSimulator(cfg, self.bus, self.rng)
        self.clients = ClientSimulator(cfg, self.bus, self.market, self.rng)
        self.risk = RiskEngine(
            symbols=[i.symbol for i in cfg.instruments],
            client_names=[c.name for c in cfg.clients],
        )
        self.snapshotter = Snapshotter(cfg, self.bus, self.risk)
        self._consumer_tasks: list[asyncio.Task[None]] = []

    async def _consume_ticks(self) -> None:
        sub = self.bus.subscribe(MarketSimulator.TOPIC, maxsize=2048)
        try:
            async for tick in sub:
                self.risk.on_tick(tick)
        finally:
            sub.close()

    async def _consume_trades(self) -> None:
        sub = self.bus.subscribe(ClientSimulator.TOPIC, maxsize=4096)
        try:
            async for trade in sub:
                self.risk.on_trade(trade)
        finally:
            sub.close()

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._consumer_tasks = [
            loop.create_task(self._consume_ticks(), name="risk:ticks"),
            loop.create_task(self._consume_trades(), name="risk:trades"),
        ]
        self.market.start()
        self.clients.start()
        self.snapshotter.start()
        log.info(
            "engine started: %d instruments, %d clients, tick=%.1fHz snapshot=%.1fHz",
            len(self.cfg.instruments),
            len(self.cfg.clients),
            self.cfg.tick_hz,
            self.cfg.snapshot_hz,
        )

    async def stop(self) -> None:
        await self.snapshotter.stop()
        await self.clients.stop()
        await self.market.stop()
        for t in self._consumer_tasks:
            t.cancel()
        for t in self._consumer_tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass


def create_app(cfg: AppConfig | None = None) -> FastAPI:
    cfg = cfg or load_config()
    engine = Engine(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine.start()
        try:
            yield
        finally:
            await engine.stop()

    app = FastAPI(title="Finalto Risk Dashboard", lifespan=lifespan)
    app.state.engine = engine

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "instruments": [i.symbol for i in cfg.instruments],
            "clients": [c.name for c in cfg.clients],
            "snapshot_hz": cfg.snapshot_hz,
            "tick_hz": cfg.tick_hz,
        }

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        # Send initial config + buffered history so the dashboard can render
        # immediately even if the engine has been running for a while.
        try:
            await socket.send_text(json.dumps({
                "type": "init",
                "config": {
                    "instruments": [i.symbol for i in cfg.instruments],
                    "clients": [c.name for c in cfg.clients],
                    "snapshot_hz": cfg.snapshot_hz,
                    "tick_hz": cfg.tick_hz,
                    "pnl_history_seconds": cfg.pnl_history_seconds,
                },
                "history": list(engine.snapshotter.pnl_history),
            }))
        except WebSocketDisconnect:
            return

        sub = engine.bus.subscribe(Snapshotter.TOPIC, maxsize=64)
        try:
            async for snap in sub:
                payload = json.dumps({"type": "snapshot", "data": snap})
                try:
                    await socket.send_text(payload)
                except WebSocketDisconnect:
                    break
                except Exception:
                    log.exception("ws send failed; closing socket")
                    break
        finally:
            sub.close()
            try:
                await socket.close()
            except Exception:
                pass

    return app


# Module-level app for `uv run uvicorn app.server:app` users.
app = create_app()
