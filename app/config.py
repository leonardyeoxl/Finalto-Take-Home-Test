"""Configuration: instruments, clients, and rates.

All knobs read from environment variables with sensible defaults so the
reviewer can stress-test (e.g. ``INSTRUMENT_COUNT=8 CLIENT_COUNT=100
TICK_HZ=50 uv run python -m app``) without code changes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


def _env_optional_int(name: str) -> int | None:
    raw = os.environ.get(name)
    return int(raw) if raw else None


@dataclass(frozen=True)
class InstrumentConfig:
    symbol: str
    start_price: float
    annual_vol: float       # log-return vol used to scale per-tick step
    spread_bps: float       # half-spread is spread_bps / 2 of mid
    tick_size: float        # min price increment for display rounding


@dataclass(frozen=True)
class ClientConfig:
    name: str
    trades_per_minute: float    # Poisson arrival rate
    base_size: float            # typical trade notional, in USD
    directional_bias: float     # 0.0 = symmetric, +0.2 = mildly buy-biased
    instrument_weights: dict[str, float] = field(default_factory=dict)


# A small catalogue of FX + commodity + crypto symbols. INSTRUMENT_COUNT slices
# from the front of the list, so default of 5 yields the first five.
_ALL_INSTRUMENTS: list[InstrumentConfig] = [
    InstrumentConfig("EURUSD", 1.0850, 0.07, 1.5, 0.00001),
    InstrumentConfig("GBPUSD", 1.2650, 0.09, 2.0, 0.00001),
    InstrumentConfig("USDJPY", 155.20, 0.10, 1.5, 0.001),
    InstrumentConfig("XAUUSD", 2350.0, 0.16, 4.0, 0.01),
    InstrumentConfig("BTCUSD", 67000.0, 0.65, 8.0, 0.5),
    InstrumentConfig("AUDUSD", 0.6650, 0.10, 2.5, 0.00001),
    InstrumentConfig("USDCAD", 1.3650, 0.07, 2.0, 0.00001),
    InstrumentConfig("ETHUSD", 3500.0, 0.75, 12.0, 0.05),
]


@dataclass(frozen=True)
class AppConfig:
    host: str
    port: int
    instruments: tuple[InstrumentConfig, ...]
    clients: tuple[ClientConfig, ...]
    tick_hz: float
    snapshot_hz: float
    pnl_history_seconds: int
    seed: int | None

    @property
    def tick_dt(self) -> float:
        return 1.0 / self.tick_hz

    @property
    def snapshot_dt(self) -> float:
        return 1.0 / self.snapshot_hz


def _build_clients(count: int, instruments: tuple[InstrumentConfig, ...]) -> tuple[ClientConfig, ...]:
    """Generate ``count`` mock clients with varying behaviour profiles.

    Profiles cycle through ``low/med/high`` activity, and each client gets a
    slight directional bias and per-instrument preference so the resulting
    book has interesting structure (some clients are net buyers of EURUSD,
    some hammer BTCUSD, etc.).
    """

    profiles = [
        # (rate trades/min, base size, bias)
        (4.0, 50_000, +0.05),    # retail-ish, small, slight buy bias
        (12.0, 250_000, -0.10),  # active, medium, sell bias
        (2.0, 1_000_000, +0.15), # institutional, large, buy bias
    ]
    clients: list[ClientConfig] = []
    syms = [i.symbol for i in instruments]
    for i in range(count):
        rate, size, bias = profiles[i % len(profiles)]
        # Each client slightly favours 1-2 instruments (deterministic by index).
        weights = {s: 1.0 for s in syms}
        weights[syms[i % len(syms)]] = 3.0
        if len(syms) > 1:
            weights[syms[(i + 1) % len(syms)]] = 2.0
        clients.append(
            ClientConfig(
                name=f"client_{i + 1:03d}",
                trades_per_minute=rate,
                base_size=size,
                directional_bias=bias,
                instrument_weights=weights,
            )
        )
    return tuple(clients)


def load_config() -> AppConfig:
    """Build the runtime config from environment variables."""

    instrument_count = max(1, min(_env_int("INSTRUMENT_COUNT", 5), len(_ALL_INSTRUMENTS)))
    client_count = max(1, _env_int("CLIENT_COUNT", 10))
    instruments = tuple(_ALL_INSTRUMENTS[:instrument_count])
    return AppConfig(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=_env_int("PORT", 8000),
        instruments=instruments,
        clients=_build_clients(client_count, instruments),
        tick_hz=_env_float("TICK_HZ", 10.0),
        snapshot_hz=_env_float("SNAPSHOT_HZ", 5.0),
        pnl_history_seconds=_env_int("PNL_HISTORY_SECONDS", 600),
        seed=_env_optional_int("SEED"),
    )
