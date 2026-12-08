"""
canary_metronome.py

Harness strategy #1: SPY, 5-min bars.
Its job is to exercise live-trading infrastructure on a fully deterministic
schedule — order types, cancels, working-order dedup, EOD flatten — not to
make money. Exempt from the repo's normal 9-step research workflow (see
docs/STRATEGY.md's canary convention).

Schedule
--------
On every 30-minute action point from 10:00 to 15:30 ET (`utils.market_calendar
.ACTION_WINDOW_START/END`), the target position advances one step through a
fixed 6-state cycle — `[+Q, 0, -Q, +Q, -Q, 0]` — and the strategy emits
whatever single order closes the gap between the (broker-confirmed, injected)
current position and that target. Consecutive states are always a different
sign/magnitude, so this sequence of deltas is, in order: buy, sell,
sell-through-flat-to-short, buy-through-flip, sell-through-flip, buy — every
transition a two-state inventory strategy can make, each exercised at least
once per six action points (roughly twice a trading day).

Independently, the order type used for that action point's order rotates
MKT -> marketable-LMT -> passive-LMT (passive gets `cancel_after_s=600`, the
DB-driven cancel scheduler) so that over time every (transition,
order type) pair gets covered, not just every transition under one order
type. "Marketable" / "passive" are approximated off the bar's close since no
live L1 quote is available at this frequency — a small aggressive/passive
offset around close, not a real spread cross.

A once-daily 1-share DAY-tif probe order (`blocking=False`, so it neither
suppresses nor is suppressed by anything else this strategy emits) fires at
the 09:30 ET session-open bar — deliberately a different time-of-day than
any action point so the two never compete for this bar's single order slot
(`on_bar` returns at most one `OrderRequest`). It is never cancelled by this
strategy — the point is to exercise IBKR's own DAY-expiry handling at the
close, not our cancel path (the passive-LMT leg above already covers that).

Flatten
-------
Once the bar's ET time reaches `utils.market_calendar.flatten_time` for that
date (15:35 ET on a regular day; earlier on a known early-close day -- a bar-start
time, acted on ~16 minutes later because of the historical-bar delay), any
open position is closed at MKT with `role="reduce"` — the kill-switch-allows-
flatten exception (`OrderRequest.role`) exists for exactly this order. This
check runs first every bar, ahead of the probe and the cycle, so nothing else
is ever considered once flatten time is reached.
"""

from __future__ import annotations

import datetime

from strategy.base_strategy import BaseStrategy
from strategy.registry import register_strategy
from strategy.signal import OrderRequest
from utils import market_calendar
from utils.log_config import setup_logger

logger = setup_logger(__name__)


# Every 30-minute mark from ACTION_WINDOW_START to ACTION_WINDOW_END inclusive
# (12 points at the default 10:00-15:30 window). Sourced from
# utils.market_calendar.action_points() (not computed locally) so the
# EOD invariant check's expected-action-count math can never silently drift
# from this schedule.
_ACTION_TIMES = market_calendar.action_points()
_ACTION_TIME_SET = frozenset(_ACTION_TIMES)


@register_strategy("canary_metronome")
class CanaryMetronomeStrategy(BaseStrategy):
    """Deterministic SPY inventory-cycling harness strategy. See module
    docstring for the full schedule.

    Parameters
    ----------
    quantity : int
        Q in the target cycle [+Q, 0, -Q, +Q, -Q, 0]. Default 10.
    aggressive_offset : float
        Fractional offset through `close` for a "marketable" LMT (e.g. 0.002
        = buy 20bp above / sell 20bp below close). Default 0.002.
    passive_offset : float
        Fractional offset away from `close` for a passive LMT that is meant
        to sit rather than fill immediately. Default 0.002.
    passive_cancel_after_s : float
        Seconds after placement the live loop's cancel scheduler should
        cancel a still-working passive LMT. Default 600.0.
    probe_quantity : int
        Size of the once-daily DAY-expiry probe order. Default 1.
    """

    name = "canary_metronome"
    harness = True

    _ORDER_TYPE_CYCLE = ("mkt", "marketable_lmt", "passive_lmt")
    # Regular NYSE session open — deliberately distinct from every action
    # point (10:00+) so the daily probe and the cycle's own order never
    # compete for on_bar's single-order return slot on the same bar.
    PROBE_TIME = datetime.time(9, 30)

    def __init__(
        self,
        quantity: int = 10,
        aggressive_offset: float = 0.002,
        passive_offset: float = 0.002,
        passive_cancel_after_s: float = 600.0,
        probe_quantity: int = 1,
    ):
        self._cycle = tuple(quantity * sign for sign in (1, 0, -1, 1, -1, 0))
        self.aggressive_offset = aggressive_offset
        self.passive_offset = passive_offset
        self.passive_cancel_after_s = passive_cancel_after_s
        self.probe_quantity = probe_quantity

        self._action_count = 0  # advances once per action point hit, ever
        self._probe_sent_date: datetime.date | None = None
        self._last_decision: dict = {}

    def on_bar(self, bar: dict, position: float = 0.0) -> OrderRequest | None:
        bar_et = market_calendar.to_et(bar["datetime"])
        bar_date, bar_tod = bar_et.date(), bar_et.time()
        close = bar["close"]
        self._last_decision = {"bar_tod": bar_tod.isoformat(), "position": position}

        flatten_at = market_calendar.flatten_time(bar_date)
        if bar_tod >= flatten_at:
            self._last_decision["phase"] = "flatten"
            if position > 0:
                return self.sell(position, role="reduce")
            if position < 0:
                return self.buy(-position, role="reduce")
            return None

        if bar_tod == self.PROBE_TIME and self._probe_sent_date != bar_date:
            self._probe_sent_date = bar_date
            self._last_decision["phase"] = "probe"
            order = self.buy(self.probe_quantity, order_type="MKT", tif="DAY", blocking=False)
            logger.info(f"date={bar_date}|daily probe order|{order}")
            return order

        if bar_tod in _ACTION_TIME_SET:
            cycle_idx = self._action_count % len(self._cycle)
            order_type = self._ORDER_TYPE_CYCLE[self._action_count % len(self._ORDER_TYPE_CYCLE)]
            self._action_count += 1

            target = self._cycle[cycle_idx]
            delta = target - position
            self._last_decision.update(
                phase="cycle", action_index=cycle_idx, target=target,
                delta=delta, order_type=order_type,
            )
            order = None
            if delta > 0:
                order = self._build_order("BUY", delta, order_type, close)
            elif delta < 0:
                order = self._build_order("SELL", -delta, order_type, close)
            if order is not None:
                logger.info(f"date={bar_date} tod={bar_tod}|{self._last_decision}|{order}")
            return order

        return None

    def _build_order(self, action: str, quantity: float, order_type: str, close: float) -> OrderRequest:
        build = self.buy if action == "BUY" else self.sell
        sign = 1 if action == "BUY" else -1

        if order_type == "mkt":
            return build(quantity, order_type="MKT")
        if order_type == "marketable_lmt":
            limit = close * (1 + sign * self.aggressive_offset)
            return build(quantity, order_type="LMT", limit_price=round(limit, 2))
        # passive_lmt: priced away from the market so it's meant to rest,
        # cleaned up by the cancel scheduler if never filled.
        limit = close * (1 - sign * self.passive_offset)
        return build(
            quantity, order_type="LMT", limit_price=round(limit, 2),
            cancel_after_s=self.passive_cancel_after_s,
        )

    def decision_state(self) -> dict:
        return dict(self._last_decision)
