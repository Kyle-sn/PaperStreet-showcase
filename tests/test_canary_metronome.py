"""
Tests for strategy/canary/canary_metronome.py: the deterministic SPY inventory-cycling schedule, order-type
rotation, the once-daily probe, and the EOD flatten (including an
early-close day).
"""

import pandas as pd
import pytest

from strategy.canary.canary_metronome import CanaryMetronomeStrategy
from strategy.registry import STRATEGY_REGISTRY, build_strategy

CLOSE = 100.0


def _bar(date_str: str, time_str: str, close: float = CLOSE) -> dict:
    ts = pd.Timestamp(f"{date_str} {time_str}", tz="America/New_York")
    return {"datetime": ts, "open": close, "high": close, "low": close,
            "close": close, "volume": 1000}


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def test_registry_wiring():
    import strategy  # noqa: F401  (populates the registry)
    assert "canary_metronome" in STRATEGY_REGISTRY
    assert STRATEGY_REGISTRY["canary_metronome"].harness is True
    built = build_strategy("canary_metronome", symbols=["SPY"])
    assert built.symbol == "SPY" and built.name == "canary_metronome"


# ---------------------------------------------------------------------------
# The 6-state target cycle and its order-type rotation
# ---------------------------------------------------------------------------

# (expected action, expected |delta|) at each of the 6 cycle states, driven
# from a position that exactly tracks the prior emitted order (immediate fill).
EXPECTED_CYCLE = [
    ("BUY", 10),   # 0 -> +10
    ("SELL", 10),  # +10 -> 0
    ("SELL", 10),  # 0 -> -10 (sell-through-flat-to-short)
    ("BUY", 20),   # -10 -> +10 (buy-through-flip)
    ("SELL", 20),  # +10 -> -10 (sell-through-flip)
    ("BUY", 10),   # -10 -> 0
]
ACTION_TIMES = ["10:00:00", "10:30:00", "11:00:00", "11:30:00", "12:00:00", "12:30:00",
                "13:00:00", "13:30:00", "14:00:00", "14:30:00", "15:00:00", "15:30:00"]
ORDER_TYPE_ROTATION = ["mkt", "marketable_lmt", "passive_lmt"]


def test_full_day_cycle_matches_expected_transitions_and_order_types():
    strat = CanaryMetronomeStrategy(quantity=10)
    position = 0.0
    for i, tod in enumerate(ACTION_TIMES):
        signal = strat.on_bar(_bar("2026-09-30", tod), position=position)
        exp_action, exp_qty = EXPECTED_CYCLE[i % 6]
        assert signal is not None
        assert (signal.action, signal.quantity) == (exp_action, exp_qty)
        assert strat.decision_state()["order_type"] == ORDER_TYPE_ROTATION[i % 3]
        position += signal.quantity if signal.action == "BUY" else -signal.quantity


def test_mkt_order_has_no_limit_price():
    strat = CanaryMetronomeStrategy(quantity=10)
    signal = strat.on_bar(_bar("2026-09-30", "10:00:00"), position=0.0)  # idx0 -> mkt
    assert signal.order_type == "MKT"
    assert signal.limit_price is None
    assert signal.cancel_after_s is None


def test_marketable_lmt_prices_through_the_close():
    strat = CanaryMetronomeStrategy(quantity=10, aggressive_offset=0.002)
    strat.on_bar(_bar("2026-09-30", "10:00:00"), position=0.0)  # BUY 10, mkt
    signal = strat.on_bar(_bar("2026-09-30", "10:30:00"), position=10.0)  # SELL 10, marketable_lmt
    assert signal.action == "SELL" and signal.order_type == "LMT"
    assert signal.limit_price == pytest.approx(CLOSE * (1 - 0.002), abs=1e-6)
    assert signal.cancel_after_s is None


def test_passive_lmt_prices_away_from_the_close_and_schedules_a_cancel():
    strat = CanaryMetronomeStrategy(quantity=10, passive_offset=0.002,
                                    passive_cancel_after_s=600.0)
    strat.on_bar(_bar("2026-09-30", "10:00:00"), position=0.0)   # BUY 10, mkt
    strat.on_bar(_bar("2026-09-30", "10:30:00"), position=10.0)  # SELL 10, marketable_lmt
    signal = strat.on_bar(_bar("2026-09-30", "11:00:00"), position=0.0)  # SELL 10, passive_lmt
    assert signal.action == "SELL" and signal.order_type == "LMT"
    assert signal.limit_price == pytest.approx(CLOSE * (1 + 0.002), abs=1e-6)
    assert signal.cancel_after_s == 600.0


def test_between_action_points_is_a_noop():
    strat = CanaryMetronomeStrategy()
    assert strat.on_bar(_bar("2026-09-30", "10:05:00"), position=0.0) is None


def test_gap_between_last_action_point_and_flatten_is_a_noop():
    strat = CanaryMetronomeStrategy()
    assert strat.on_bar(_bar("2026-09-30", "15:35:00"), position=0.0) is None


# ---------------------------------------------------------------------------
# Daily probe
# ---------------------------------------------------------------------------

def test_daily_probe_fires_once_at_session_open():
    strat = CanaryMetronomeStrategy(probe_quantity=1)
    signal = strat.on_bar(_bar("2026-09-30", "09:30:00"), position=0.0)
    assert signal is not None
    assert signal.action == "BUY" and signal.quantity == 1
    assert signal.order_type == "MKT" and signal.tif == "DAY"
    assert signal.blocking is False

    # Same day, same bar time again (e.g. a replayed poll) must not re-fire.
    assert strat.on_bar(_bar("2026-09-30", "09:30:00"), position=1.0) is None


def test_daily_probe_fires_again_on_a_new_day():
    strat = CanaryMetronomeStrategy()
    strat.on_bar(_bar("2026-09-30", "09:30:00"), position=0.0)
    signal = strat.on_bar(_bar("2026-10-01", "09:30:00"), position=0.0)
    assert signal is not None and signal.blocking is False


# ---------------------------------------------------------------------------
# EOD flatten
# ---------------------------------------------------------------------------

def test_flatten_closes_a_long_position():
    strat = CanaryMetronomeStrategy()
    signal = strat.on_bar(_bar("2026-09-30", "15:35:00"), position=7.0)
    assert signal.action == "SELL" and signal.quantity == 7 and signal.role == "reduce"


def test_flatten_closes_a_short_position():
    strat = CanaryMetronomeStrategy()
    signal = strat.on_bar(_bar("2026-09-30", "15:35:00"), position=-4.0)
    assert signal.action == "BUY" and signal.quantity == 4 and signal.role == "reduce"


def test_flatten_is_a_noop_when_already_flat():
    strat = CanaryMetronomeStrategy()
    assert strat.on_bar(_bar("2026-09-30", "15:35:00"), position=0.0) is None


def test_flatten_fires_earlier_on_an_early_close_day():
    strat = CanaryMetronomeStrategy()
    # Day after Thanksgiving 2026: early close 13:00 ET -> flatten at 12:35.
    assert strat.on_bar(_bar("2026-11-27", "12:30:00"), position=0.0) is not None  # action point
    signal = strat.on_bar(_bar("2026-11-27", "12:35:00"), position=10.0)
    assert signal.action == "SELL" and signal.role == "reduce"


def test_last_action_point_is_not_preempted_by_flatten():
    strat = CanaryMetronomeStrategy()
    strat.on_bar(_bar("2026-09-30", "15:30:00"), position=0.0)
    assert strat._last_decision.get("phase") == "cycle"
