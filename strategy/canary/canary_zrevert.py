"""
canary_zrevert.py

Harness strategy #2: QQQ, 5-min bars,
a real (if simple) mean-reversion signal rather than a fixed schedule like
`canary_metronome`. Its job is still infrastructure exercise, not alpha — it
is exempt from the repo's normal 9-step research workflow (see
docs/STRATEGY.md's canary convention) — but a
data-driven entry/exit path covers order flow `canary_metronome`'s fixed
schedule cannot: variable timing, variable sizing, and an exit driven by the
signal reverting rather than by the clock.

Signal
------
z = (close - SMA(sma_period)) / population-std(sma_period), both from a
single `RollingWindow(sma_period)` (default 24 bars = 2 hours of 5-min data).
Entries fire only while flat and only inside the shared harness trading
window (`utils.market_calendar.ACTION_WINDOW_START/END`, 10:00-15:30 ET):
z > entry_z (default 2.0) sells short, z < -entry_z buys long. The position
exits on reversion (|z| < exit_z, default 0.5) or the EOD flatten, whichever
comes first — never both scaled in nor held past the window.

Sizing
------
Inverse-ATR, so a calmer tape gets a larger clip and a choppier one a
smaller one, capped by a fixed max notional: shares = min(atr_dollar_risk /
ATR(atr_period), max_notional / close). `SimpleATR` (strategy/indicators.py)
is deliberately the plain-mean form, not Wilder-smoothed — the live-loop
warm-up design constraint (docs/STRATEGY.md "State and Warm-Up") requires
every indicator here to be a pure function of the last N bars so a mid-day
restart reproduces state exactly; `warmup_bars` below covers the larger of
the two lookbacks.

Position sourcing
------------------
Not self-tracked (Position Rule, docs/STRATEGY.md): position is the injected
broker-confirmed value, so a downstream-rejected signal never desyncs
internal inventory.
"""

from __future__ import annotations

from strategy.base_strategy import BaseStrategy
from strategy.indicators import RollingWindow, SimpleATR
from strategy.registry import register_strategy
from strategy.signal import OrderRequest
from utils import market_calendar
from utils.log_config import setup_logger

logger = setup_logger(__name__)


@register_strategy("canary_zrevert")
class CanaryZRevertStrategy(BaseStrategy):
    """QQQ z-score mean-reversion harness strategy. See module docstring.

    Parameters
    ----------
    sma_period : int
        Lookback for the z-score's mean/std. Default 24 (2 hours of 5-min bars).
    atr_period : int
        Lookback for the sizing ATR. Default 14.
    entry_z : float
        Enter when |z| exceeds this. Default 2.0.
    exit_z : float
        Exit an open position when |z| falls below this. Default 0.5.
    atr_dollar_risk : float
        Target dollar risk per trade; shares = atr_dollar_risk / ATR, before
        the max-notional cap. Default 2_000.0.
    max_notional : float
        Hard cap on entry notional regardless of the ATR-scaled size.
        Default 50_000.0.
    """

    name = "canary_zrevert"
    harness = True

    def __init__(
        self,
        sma_period: int = 24,
        atr_period: int = 14,
        entry_z: float = 2.0,
        exit_z: float = 0.5,
        atr_dollar_risk: float = 2_000.0,
        max_notional: float = 50_000.0,
    ):
        self.entry_z = entry_z
        self.exit_z = exit_z
        self.atr_dollar_risk = atr_dollar_risk
        self.max_notional = max_notional

        self.sma = RollingWindow(sma_period)
        self.atr = SimpleATR(atr_period)
        # Both indicators are finite-memory and warm-up must prime whichever
        # is longer so neither is still in its own warm-up once the live
        # cursor starts.
        self.warmup_bars = max(sma_period, atr_period)

        self._last_decision: dict = {}

    def on_bar(self, bar: dict, position: float = 0.0) -> OrderRequest | None:
        close = bar["close"]
        self.sma.append(close)
        self.atr.update(bar["high"], bar["low"], close)

        if not (self.sma.ready and self.atr.ready):
            self._last_decision = {"phase": "warmup"}
            return None

        std = self.sma.std()
        z = (close - self.sma.mean()) / std if std > 0 else 0.0

        bar_et = market_calendar.to_et(bar["datetime"])
        bar_date, bar_tod = bar_et.date(), bar_et.time()
        self._last_decision = {"z": z, "atr": self.atr.value, "position": position}

        flatten_at = market_calendar.flatten_time(bar_date)
        if bar_tod >= flatten_at:
            self._last_decision["phase"] = "flatten"
            return self._flatten(position)

        if position != 0:
            if abs(z) < self.exit_z:
                self._last_decision["phase"] = "exit"
                return self._flatten(position)
            self._last_decision["phase"] = "hold"
            return None

        if not (market_calendar.ACTION_WINDOW_START <= bar_tod <= market_calendar.ACTION_WINDOW_END):
            self._last_decision["phase"] = "outside_window"
            return None

        if z > self.entry_z:
            qty = self._size(close)
            self._last_decision.update(phase="entry_short", qty=qty)
            return self.sell(qty) if qty > 0 else None
        if z < -self.entry_z:
            qty = self._size(close)
            self._last_decision.update(phase="entry_long", qty=qty)
            return self.buy(qty) if qty > 0 else None

        self._last_decision["phase"] = "flat_no_signal"
        return None

    def _flatten(self, position: float) -> OrderRequest | None:
        if position > 0:
            return self.sell(position, role="reduce")
        if position < 0:
            return self.buy(-position, role="reduce")
        return None

    def _size(self, close: float) -> int:
        atr = self.atr.value
        if not atr:
            return 0
        risk_qty = self.atr_dollar_risk / atr
        cap_qty = self.max_notional / close
        return int(min(risk_qty, cap_qty))

    def decision_state(self) -> dict:
        return dict(self._last_decision)
