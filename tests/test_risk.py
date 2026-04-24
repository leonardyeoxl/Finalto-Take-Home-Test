"""Risk-engine math sanity tests.

Covers the trade flow scenarios that are easy to get wrong:
* opening from flat (long & short),
* adding to an existing position (avg price roll),
* partial close (realized P&L sign + remaining position),
* full close (realized P&L + flat reset),
* position flip (close-then-open in opposite direction),
* monetization sign on buy vs sell,
* per-client attribution.
"""

from __future__ import annotations

import math

from app.clients import Trade
from app.risk import RiskEngine

SYMBOL = "EURUSD"
CLIENT = "client_001"


def _engine() -> RiskEngine:
    return RiskEngine(symbols=[SYMBOL], client_names=[CLIENT])


def _trade(side: str, qty: float, mid: float, half_spread: float) -> Trade:
    """Build a Trade where the client crosses the spread we're showing.

    Client buy → fills at our ask (mid + half_spread).
    Client sell → fills at our bid (mid - half_spread).
    """
    price = mid + half_spread if side == "buy" else mid - half_spread
    return Trade(
        client=CLIENT,
        symbol=SYMBOL,
        side=side,        # type: ignore[arg-type]
        qty=qty,
        price=price,
        mid_at_trade=mid,
        ts=0.0,
    )


# ---------------------------------------------------------------- opening

def test_open_short_from_client_buy() -> None:
    eng = _engine()
    eng.on_trade(_trade("buy", 100, mid=1.10, half_spread=0.0001))
    [s] = eng.instruments()
    # Client bought 100 → we are short 100 at mid=1.10.
    assert s.position == -100
    assert s.avg_price == 1.10
    # Monetization = (ask - mid) * qty = 0.0001 * 100 = 0.01.
    assert math.isclose(s.monetization, 0.01, abs_tol=1e-12)
    assert s.realized_pnl == 0.0


def test_open_long_from_client_sell() -> None:
    eng = _engine()
    eng.on_trade(_trade("sell", 50, mid=1.10, half_spread=0.0002))
    [s] = eng.instruments()
    assert s.position == 50
    assert s.avg_price == 1.10
    assert math.isclose(s.monetization, 0.01, abs_tol=1e-12)


# ---------------------------------------------------------------- adding

def test_add_to_long_rolls_average() -> None:
    eng = _engine()
    eng.on_trade(_trade("sell", 100, mid=1.10, half_spread=0.0))   # we long 100 @ 1.10
    eng.on_trade(_trade("sell", 100, mid=1.20, half_spread=0.0))   # we long another 100 @ 1.20
    [s] = eng.instruments()
    assert s.position == 200
    assert math.isclose(s.avg_price, 1.15, abs_tol=1e-12)
    assert s.realized_pnl == 0.0   # nothing closed yet


# ------------------------------------------------------------ closing

def test_partial_close_books_realized() -> None:
    eng = _engine()
    eng.on_trade(_trade("sell", 100, mid=1.10, half_spread=0.0))  # we long 100 @ 1.10
    # Mid moves to 1.20; client now buys 30 (we sell 30 of our long inventory).
    eng.on_trade(_trade("buy", 30, mid=1.20, half_spread=0.0))
    [s] = eng.instruments()
    assert s.position == 70
    assert math.isclose(s.avg_price, 1.10, abs_tol=1e-12)
    # Realized = (1.20 - 1.10) * 30 closed long = +3.0
    assert math.isclose(s.realized_pnl, 3.0, abs_tol=1e-12)


def test_full_close_resets_avg() -> None:
    eng = _engine()
    eng.on_trade(_trade("buy", 100, mid=1.10, half_spread=0.0))   # we short 100 @ 1.10
    eng.on_trade(_trade("sell", 100, mid=1.05, half_spread=0.0))  # we cover at 1.05
    [s] = eng.instruments()
    assert s.position == 0
    assert s.avg_price == 0.0
    # Realized = (1.05 - 1.10) * (-100 closed) = +5.0 (short, price down)
    assert math.isclose(s.realized_pnl, 5.0, abs_tol=1e-12)


# ----------------------------------------------------------------- flip

def test_flip_long_to_short() -> None:
    eng = _engine()
    eng.on_trade(_trade("sell", 100, mid=1.10, half_spread=0.0))  # long 100 @ 1.10
    eng.on_trade(_trade("buy", 150, mid=1.20, half_spread=0.0))   # close 100, open 50 short @ 1.20
    [s] = eng.instruments()
    assert s.position == -50
    assert math.isclose(s.avg_price, 1.20, abs_tol=1e-12)
    # Realized on the closed-out 100 long: (1.20 - 1.10) * 100 = +10.0
    assert math.isclose(s.realized_pnl, 10.0, abs_tol=1e-12)


# ----------------------------------------------------------- mark to market

def test_unrealized_marks_to_current_mid() -> None:
    eng = _engine()
    eng.on_trade(_trade("sell", 100, mid=1.10, half_spread=0.0))  # long 100 @ 1.10
    # Tick moves the mid.
    from app.market import Tick
    eng.on_tick(Tick(symbol=SYMBOL, bid=1.149, ask=1.151, mid=1.15, ts=0.0))
    [s] = eng.instruments()
    assert math.isclose(s.unrealized(), (1.15 - 1.10) * 100, abs_tol=1e-12)
    totals = eng.totals()
    assert math.isclose(totals["pnl"], totals["realized"] + totals["monetization"] + totals["unrealized"])


# ---------------------------------------------------------------- monet sign

def test_monetization_always_non_negative_on_normal_flow() -> None:
    eng = _engine()
    eng.on_trade(_trade("buy", 100, mid=1.10, half_spread=0.0001))   # client buys at our ask
    eng.on_trade(_trade("sell", 100, mid=1.10, half_spread=0.0001))  # client sells at our bid
    [s] = eng.instruments()
    # 0.0001 * 100 + 0.0001 * 100 = 0.02
    assert math.isclose(s.monetization, 0.02, abs_tol=1e-12)
    # And the position nets back to flat with zero realised inventory P&L
    # because both legs printed at the same mid.
    assert s.position == 0
    assert math.isclose(s.realized_pnl, 0.0, abs_tol=1e-12)


# ---------------------------------------------------------- client attribution

def test_per_client_attribution_tracks_yield() -> None:
    eng = RiskEngine(symbols=[SYMBOL], client_names=["a", "b"])
    # a buys 100 @ ask=1.1001 (mid=1.10) → we go short 100, avg=1.10
    eng.on_trade(Trade(client="a", symbol=SYMBOL, side="buy",  qty=100, price=1.1001, mid_at_trade=1.10, ts=0))
    # b sells 50 @ bid=1.1499 (mid=1.15) → we cover 50 of the short (no flip)
    eng.on_trade(Trade(client="b", symbol=SYMBOL, side="sell", qty=50,  price=1.1499, mid_at_trade=1.15, ts=0))
    cs = {c.name: c for c in eng.clients()}
    # a's monetization = (mid - ask) * (-100) = (1.10 - 1.1001) * (-100) = 0.01
    assert math.isclose(cs["a"].monetization, 0.01, abs_tol=1e-9)
    # b's realized = (mid - avg) * closed = (1.15 - 1.10) * (-50) = -2.5
    # (we held a short, price moved against us, b's trade locked in part of that loss)
    assert math.isclose(cs["b"].realized_attribution, -2.5, abs_tol=1e-9)
    # b's monetization on 50 units: (1.15 - 1.1499) * 50 = 0.005
    assert math.isclose(cs["b"].monetization, 0.005, abs_tol=1e-9)
    assert cs["a"].trades == 1 and cs["b"].trades == 1
    # Net yield extracted from b's flow includes both spread + adverse close.
    assert math.isclose(cs["b"].yield_value(), -2.495, abs_tol=1e-9)
