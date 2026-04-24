"""Risk engine: positions, P&L, monetization, attribution.

Convention: **client buy ⇒ we are short, client sell ⇒ we are long**. So a
client buy of size ``q`` shifts our position by ``-q``, and a client sell by
``+q``. Average prices and inventory P&L are booked at *mid*; the bid/ask
markup the client paid us is tracked separately as **monetization**. This
keeps the two sources of P&L cleanly decomposable:

    total P&L = monetization + realized_inventory + unrealized_inventory

where
    monetization        = sum_{trades} |mid - trade_price| * qty   (spread captured)
    realized_inventory  = mid-to-mid P&L locked in on closed lots
    unrealized_inventory = (current_mid - avg_price) * position
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .clients import Trade
from .market import Tick


@dataclass
class InstrumentState:
    symbol: str
    position: float = 0.0          # signed; positive = long
    avg_price: float = 0.0         # weighted avg entry, booked at mid
    realized_pnl: float = 0.0      # mid-to-mid realized
    monetization: float = 0.0      # spread captured on this instrument
    last_mid: float = 0.0          # for mark-to-market

    def unrealized(self) -> float:
        if self.position == 0.0:
            return 0.0
        return (self.last_mid - self.avg_price) * self.position

    def total_pnl(self) -> float:
        return self.realized_pnl + self.monetization + self.unrealized()


@dataclass
class ClientState:
    name: str
    monetization: float = 0.0
    realized_attribution: float = 0.0   # realized inventory P&L from THEIR trades
    volume_notional: float = 0.0        # sum of qty * mid_at_trade
    trades: int = 0

    def yield_value(self) -> float:
        """Net yield extracted from this client's flow."""
        return self.monetization + self.realized_attribution


@dataclass
class _TradeImpact:
    realized: float
    monetization: float


class RiskEngine:
    """Stateful book. Single-threaded; only the asyncio loop touches it."""

    def __init__(self, symbols: list[str], client_names: list[str]) -> None:
        self._instruments: dict[str, InstrumentState] = {
            s: InstrumentState(symbol=s) for s in symbols
        }
        self._clients: dict[str, ClientState] = {
            n: ClientState(name=n) for n in client_names
        }

    # ---- producers feed the engine through these two methods ----

    def on_tick(self, tick: Tick) -> None:
        st = self._instruments.get(tick.symbol)
        if st is not None:
            st.last_mid = tick.mid

    def on_trade(self, trade: Trade) -> _TradeImpact:
        st = self._instruments.get(trade.symbol)
        if st is None:
            return _TradeImpact(0.0, 0.0)

        # Signed delta to OUR position. Client buy ⇒ we go short.
        signed_dq = -trade.qty if trade.side == "buy" else trade.qty
        mid = trade.mid_at_trade

        # Spread we captured = (trade_price - mid) on the side we sold to /
        # bought from. Equivalent compact form below is always non-negative
        # for a normal client-trades-against-our-quote flow.
        monetization = (mid - trade.price) * signed_dq

        realized = 0.0
        pos = st.position
        avg = st.avg_price

        if pos == 0.0:
            # Opening from flat.
            st.position = signed_dq
            st.avg_price = mid
        elif (pos > 0.0 and signed_dq > 0.0) or (pos < 0.0 and signed_dq < 0.0):
            # Same direction → growing. Roll the volume-weighted avg.
            new_pos = pos + signed_dq
            st.avg_price = (pos * avg + signed_dq * mid) / new_pos
            st.position = new_pos
        else:
            # Opposite direction → reducing or flipping.
            if abs(signed_dq) <= abs(pos):
                # Pure reduction. The closed quantity has the SAME sign as pos.
                closed = -signed_dq
                realized = (mid - avg) * closed
                new_pos = pos + signed_dq
                st.position = new_pos
                if new_pos == 0.0:
                    st.avg_price = 0.0
                # else avg unchanged when reducing.
            else:
                # Flip: close all of `pos`, open the remainder at mid.
                closed = pos
                realized = (mid - avg) * closed
                st.position = signed_dq + pos   # opposite sign of original pos
                st.avg_price = mid

        st.realized_pnl += realized
        st.monetization += monetization
        st.last_mid = mid   # trade implies a mid observation

        # Per-client attribution.
        cs = self._clients.get(trade.client)
        if cs is not None:
            cs.monetization += monetization
            cs.realized_attribution += realized
            cs.volume_notional += trade.qty * mid
            cs.trades += 1

        return _TradeImpact(realized=realized, monetization=monetization)

    # ---- read-only views for the snapshotter ----

    def instruments(self) -> list[InstrumentState]:
        return list(self._instruments.values())

    def clients(self) -> list[ClientState]:
        return list(self._clients.values())

    def totals(self) -> dict[str, float]:
        realized = sum(s.realized_pnl for s in self._instruments.values())
        monet = sum(s.monetization for s in self._instruments.values())
        unrealized = sum(s.unrealized() for s in self._instruments.values())
        return {
            "pnl": realized + monet + unrealized,
            "monetization": monet,
            "realized": realized,
            "unrealized": unrealized,
            "inventory": realized + unrealized,   # mid-to-mid component
        }
