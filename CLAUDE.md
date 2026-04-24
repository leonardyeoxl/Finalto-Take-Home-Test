# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Setup and run (cross-platform; `uv` is required, no `requirements.txt`):

```bash
uv sync                       # install all deps into .venv
uv run python -m app          # start server on http://localhost:8000
uv run pytest                 # run full test suite
uv run pytest tests/test_risk.py::test_flip_long_to_short -v   # single test
SEED=42 uv run python -m app  # deterministic simulation (otherwise random)
```

Stress / load test the dashboard at ~10× default load:

```bash
INSTRUMENT_COUNT=8 CLIENT_COUNT=100 TICK_HZ=50 uv run python -m app
```

All knobs (`INSTRUMENT_COUNT`, `CLIENT_COUNT`, `TICK_HZ`, `SNAPSHOT_HZ`, `PNL_HISTORY_SECONDS`, `SEED`, `HOST`, `PORT`) are env-overridable; defaults live in `app/config.py`.

## Architecture

Single Python process, single asyncio event loop. The whole pipeline is in-process pub/sub:

```
MarketSimulator(N tasks) ─┐
                          ├─► EventBus ─► RiskEngine ─► Snapshotter ─► WebSocket /ws ─► browser
ClientSimulator(M tasks) ─┘    (asyncio)   (positions,    (5 Hz timer,   (Plotly.js)
                                            P&L, monet.)   bounded ring)
```

Producers (`app/market.py`, `app/clients.py`) publish `Tick` and `Trade` events to the `EventBus` (`app/bus.py`). The `RiskEngine` (`app/risk.py`) is the only consumer that maintains book state. The `Snapshotter` (`app/snapshot.py`) builds a compact JSON payload at `SNAPSHOT_HZ` and the WebSocket endpoint (`app/server.py`) fans it out to all connected browsers. Everything runs in one event loop — `RiskEngine` is intentionally not thread-safe.

### Conventions that span multiple files

- **Sign convention**: client buy ⇒ we go short, client sell ⇒ we go long. Encoded once in `RiskEngine.on_trade`: `signed_dq = -trade.qty if side == "buy" else +trade.qty`. Don't reinvent this elsewhere.
- **P&L decomposition**: `total = monetization + realized_inventory + unrealized_inventory`. Average prices and inventory P&L are booked at **mid**; the bid/ask markup the client paid us is tracked separately as **monetization**. Keeping these orthogonal is what makes the attribution chart meaningful — preserve this when extending the engine.
- **Trade size unit**: `ClientConfig.base_size` is a *USD notional intent*. The client simulator divides by mid at trade time so `Trade.qty` is in instrument units (lots / oz / coins). Sensible position magnitudes across FX, gold and crypto depend on this.

### Back-pressure / scalability

`EventBus` queues are bounded with **drop-oldest** semantics — fast producers can never block a slow consumer. Tick stream is best-effort; the **snapshot stream is the authoritative path to the browser**, so dropping a tick is harmless (the next snapshot still reflects current state). The decoupling of `TICK_HZ` from `SNAPSHOT_HZ` is the main scalability lever — if you need to handle more load, raise `TICK_HZ` freely but think twice before raising `SNAPSHOT_HZ`.

The Snapshotter uses a steady-cadence loop based on `loop.time()`, not `sleep(dt)`, so it doesn't drift if `build()` runs long.

### Server lifecycle

`app/server.py` exposes a module-level `app = create_app()` so `uv run uvicorn app.server:app` works as well as `python -m app`. The `Engine` class owns every long-lived object (bus, sims, risk, snapshotter); FastAPI's lifespan starts and stops it. Constructing `Engine` is pure — only `start()` touches the running event loop.

### Frontend (`app/static/app.js`)

Vanilla JS, Plotly.js loaded from CDN — no build step, no Node dependency at runtime. Three charts and one DOM table:

- P&L time series uses `Plotly.extendTraces` (O(1) per snapshot).
- Bar charts use `Plotly.react` with full data arrays.
- Render is throttled to ~5 Hz by `FULL_RENDER_INTERVAL_MS` regardless of incoming snapshot rate.

**Plotly layout gotcha**: each chart MUST get a freshly-built layout object with its own nested `xaxis`/`yaxis`. Plotly mutates these in place (e.g. setting `type: "date"` from a time-series chart), and a shared reference will leak the mutation into other charts — bar-chart category axes will silently turn into date axes. Use the `baseLayout()` / `AXIS()` builders at the top of `app.js`; do not share a single layout dict across charts.

## Where to look

- Risk math (positions, P&L, monetization, attribution): `app/risk.py` — covered by `tests/test_risk.py` (12 tests).
- Pub/sub + back-pressure semantics: `app/bus.py` — covered by `tests/test_bus.py`.
- Adding/changing instruments or client behaviour: edit `_ALL_INSTRUMENTS` and `_build_clients` in `app/config.py`.
- Snapshot wire format (anything the dashboard renders): `Snapshotter.build()` in `app/snapshot.py`. The frontend in `app/static/app.js` is the only consumer.
