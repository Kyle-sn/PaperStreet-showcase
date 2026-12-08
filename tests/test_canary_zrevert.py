"""
Tests for strategy/canary/canary_zrevert.py: z-score entry/exit gating, the 10:00-15:30 ET entry window,
ATR-scaled sizing capped by max notional, and the EOD flatten.
"""

import pandas as pd
import pytest

from strategy.canary.canary_zrevert import CanaryZRevertStrategy
from strategy.registry import STRATEGY_REGISTRY, build_strategy


def _bar(date_str: str, time_str: str, close: float, high: float | None = None,
        low: float | None = None) -> dict:
    ts = pd.Timestamp(f"{date_str} {time_str}", tz="America/New_York")
    high = close + 1 if high is None else high
    low = close - 1 if low is None else low
    return {"datetime": ts, "open": close, "high": high, "low": low,
            "close": close, "volume": 1000}


SMA_PERIOD = 8
ATR_PERIOD = 3
# 7 mildly-varying warm-up closes; the 8th bar each test supplies completes
# the SMA window and is what actually trips (or doesn't trip) the z-gate.
_WARMUP_CLOSES = [
    ("09:20:00", 100.0), ("09:25:00", 101.0), ("09:30:00", 99.0), ("09:35:00", 100.0),
    ("09:40:00", 102.0), ("09:45:00", 98.0), ("09:50:00", 100.0),
]
LONG_OUTLIER = 50.0    # -> z roughly -2.64 against the warm-up window above
SHORT_OUTLIER = 150.0  # -> z roughly +2.64 (symmetric)
REVERT_TO_MEAN = 100.0 # -> z == 0.0 exactly (warm-up sums to 800, /8 = 100)


def _warm_up(strat: CanaryZRevertStrategy, date: str = "2026-09-30") -> None:
    for t, c in _WARMUP_CLOSES:
        sig = strat.on_bar(_bar(date, t, c), position=0.0)
        assert sig is None


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def test_registry_wiring():
    import strategy  # noqa: F401  (populates the registry)
    assert "canary_zrevert" in STRATEGY_REGISTRY
    assert STRATEGY_REGISTRY["canary_zrevert"].harness is True
    built = build_strategy("canary_zrevert", symbols=["QQQ"])
    assert built.symbol == "QQQ" and built.name == "canary_zrevert"
    assert built.warmup_bars == 24  # max(default sma_period=24, atr_period=14)


# ---------------------------------------------------------------------------
# Warm-up
# ---------------------------------------------------------------------------

def test_no_signal_and_warmup_phase_before_both_windows_ready():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD)
    for i in range(SMA_PERIOD - 1):  # one short of the longer (sma) window
        close = 100.0 + i
        sig = strat.on_bar(_bar("2026-09-30", "10:00:00", close), position=0.0)
        assert sig is None
        assert strat.decision_state() == {"phase": "warmup"}


# ---------------------------------------------------------------------------
# Entries (flat, inside the window)
# ---------------------------------------------------------------------------

def test_entry_long_on_downside_outlier_sized_by_atr():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, entry_z=2.0,
                                  atr_dollar_risk=500.0, max_notional=50_000.0)
    _warm_up(strat)
    sig = strat.on_bar(_bar("2026-09-30", "10:00:00", LONG_OUTLIER), position=0.0)

    z = strat.decision_state()["z"]
    assert z < -2.0  # sanity: the scenario actually trips the entry gate
    assert sig is not None and sig.action == "BUY"
    expected_qty = int(min(500.0 / strat.atr.value, 50_000.0 / LONG_OUTLIER))
    assert expected_qty > 0
    assert sig.quantity == expected_qty


def test_entry_short_on_upside_outlier():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, entry_z=2.0,
                                  atr_dollar_risk=500.0, max_notional=50_000.0)
    _warm_up(strat)
    sig = strat.on_bar(_bar("2026-09-30", "10:00:00", SHORT_OUTLIER), position=0.0)

    z = strat.decision_state()["z"]
    assert z > 2.0
    assert sig is not None and sig.action == "SELL"
    expected_qty = int(min(500.0 / strat.atr.value, 50_000.0 / SHORT_OUTLIER))
    assert sig.quantity == expected_qty


def test_entry_sizing_is_capped_by_max_notional():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, entry_z=2.0,
                                  atr_dollar_risk=10_000_000.0, max_notional=1_000.0)
    _warm_up(strat)
    sig = strat.on_bar(_bar("2026-09-30", "10:00:00", LONG_OUTLIER), position=0.0)

    uncapped_risk_qty = 10_000_000.0 / strat.atr.value
    expected_qty = int(1_000.0 / LONG_OUTLIER)
    assert expected_qty < uncapped_risk_qty  # sanity: the cap is actually binding
    assert sig.quantity == expected_qty


def test_no_entry_outside_the_trading_window_even_if_z_trips():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, entry_z=2.0)
    _warm_up(strat)
    # Same outlier as the long-entry test, but before the 10:00 window opens.
    sig = strat.on_bar(_bar("2026-09-30", "09:55:00", LONG_OUTLIER), position=0.0)
    assert sig is None
    assert strat.decision_state()["phase"] == "outside_window"


# ---------------------------------------------------------------------------
# Exit / hold while in a position
# ---------------------------------------------------------------------------

def test_exit_on_reversion_below_exit_z():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, exit_z=0.5)
    _warm_up(strat)
    # Warm-up closes sum to 700; this bar brings the window to exactly 800/8
    # = 100 = this bar's own close, so z collapses to 0.0 exactly.
    signal = strat.on_bar(_bar("2026-09-30", "10:00:00", REVERT_TO_MEAN), position=15.0)
    assert strat.decision_state()["z"] == pytest.approx(0.0, abs=1e-9)
    assert signal is not None and signal.action == "SELL"
    assert signal.quantity == 15 and signal.role == "reduce"


def test_holds_position_when_still_outside_exit_band():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, exit_z=0.5)
    _warm_up(strat)
    signal = strat.on_bar(_bar("2026-09-30", "10:00:00", LONG_OUTLIER), position=15.0)
    assert abs(strat.decision_state()["z"]) >= 0.5
    assert signal is None
    assert strat.decision_state()["phase"] == "hold"


# ---------------------------------------------------------------------------
# EOD flatten
# ---------------------------------------------------------------------------

def test_flatten_overrides_everything_once_past_flatten_time():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD, entry_z=2.0)
    _warm_up(strat)
    signal = strat.on_bar(_bar("2026-09-30", "15:35:00", LONG_OUTLIER), position=-8.0)
    assert signal is not None
    assert signal.action == "BUY" and signal.quantity == 8 and signal.role == "reduce"


def test_flatten_is_a_noop_when_already_flat():
    strat = CanaryZRevertStrategy(sma_period=SMA_PERIOD, atr_period=ATR_PERIOD)
    _warm_up(strat)
    signal = strat.on_bar(_bar("2026-09-30", "15:35:00", REVERT_TO_MEAN), position=0.0)
    assert signal is None
