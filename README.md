# Risk Management Dashboard

A small real-time dashboard for a market-making book. A backend simulates a
streaming bid/ask price feed for a handful of instruments and a population of
clients trading on those prices. As trades land on the book the backend
computes positions, realised / unrealised P&L, spread monetization and
per-client yield, then pushes a snapshot 5 times per second over a WebSocket
to a browser dashboard with interactive Plotly charts.

The whole thing is one Python process and a static HTML page — no Node, no
database, no external services.

---

## Requirements

- **Python**: 3.11 or newer (uv will install one for you if missing).
- **uv**: 0.4 or newer.
- A modern browser (Chrome, Firefox, Safari, Edge).

### Install `uv`

If you do not already have `uv`, install it once:

| OS | Command |
|---|---|
| **macOS / Linux** | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| **Windows (PowerShell)** | `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 \| iex"` |
| **Homebrew** | `brew install uv` |
| **pipx** | `pipx install uv` |

Verify with `uv --version`. Full docs: <https://docs.astral.sh/uv/>.

---

## Setup & Run

From the project root:

```bash
# 1. Install the Python toolchain + all dependencies into ./.venv
uv sync

# 2. Run the dashboard server
uv run python -m app
#   (or, equivalently)
uv run finalto-dashboard
```

Then open <http://localhost:8000> in your browser. Within a second or so the
P&L curve starts moving.

To run the tests:

```bash
uv run pytest
```

That is the entire setup — no `.env`, no manual steps, no extra installs.
The exact same commands work on Windows, macOS and Linux.

---

## Configuration

Defaults are sensible for a demo. Anything below can be overridden with an
environment variable before launching the server:

| Variable | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address. |
| `PORT` | `8000` | HTTP / WS port. |
| `INSTRUMENT_COUNT` | `5` | How many of the built-in instruments to enable (max 8). |
| `CLIENT_COUNT` | `10` | Number of mock clients. |
| `TICK_HZ` | `10` | Price ticks per second per instrument. |
| `SNAPSHOT_HZ` | `5` | Snapshot broadcasts per second. |
| `PNL_HISTORY_SECONDS` | `600` | How much P&L history to keep server-side for late-joining clients. |
| `SEED` | unset | If set, makes the simulation deterministic. |

### Stress test (10× the default load)

```bash
# macOS / Linux
INSTRUMENT_COUNT=8 CLIENT_COUNT=100 TICK_HZ=50 uv run python -m app

# Windows PowerShell
$env:INSTRUMENT_COUNT=8; $env:CLIENT_COUNT=100; $env:TICK_HZ=50; uv run python -m app
```

The dashboard should remain smooth — internal tick rate is decoupled from the
broadcast rate, so the wire payload only grows with the number of instruments
and clients, not with trade activity.

---

## What the dashboard shows

1. **P&L curve** — total P&L, spread monetization (markup captured at trade
   time) and inventory P&L (mark-to-market on remaining positions) over time.
   Hover for exact values.
2. **Positions** — per-instrument live table: mid price, signed position,
   average entry, unrealised P&L, realised P&L, monetization. Recall the
   convention: **client buys → we are short, client sells → we are long**.
3. **Client yield** — bar chart of monetization and P&L contribution per
   client, sorted by P&L contribution.
4. **P&L attribution** — donut by instrument plus a stacked bar splitting
   total P&L into monetization vs inventory components.

---

## Architecture (one paragraph)

A single asyncio event loop runs N market simulators (one per instrument,
GBM random walk), M client simulators (Poisson-arrival trades against the
current bid/ask) and a `RiskEngine` that consumes every trade and updates
positions, average prices, realised P&L and monetization. A `Snapshotter`
ticks at `SNAPSHOT_HZ` and emits a compact JSON snapshot, which the
WebSocket endpoint fans out to all connected browsers. An in-memory pub/sub
bus with bounded queues + drop-oldest back-pressure keeps slow consumers
from blocking producers. See `app/` source for the full picture; modules are
small and self-contained.

---

## Layout

```
app/
├── __main__.py     # entry point: `python -m app`
├── config.py       # instruments, clients, rates (env-overridable)
├── bus.py          # async pub/sub with bounded queues
├── market.py       # mock price feed (GBM)
├── clients.py      # mock client trading behaviour
├── risk.py         # positions, PnL, monetization, attribution
├── snapshot.py     # throttled snapshot builder
├── server.py       # FastAPI app, WS endpoint, static mount
└── static/
    ├── index.html  # 4-panel dashboard layout
    └── app.js      # WS client + Plotly charts
tests/
├── test_risk.py    # PnL / monetization sanity tests
└── test_bus.py     # pub/sub fan-out + drop-oldest
```
