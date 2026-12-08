"""
Tests for strategy/indicators.py::SimpleATR (canary_zrevert's sizing
indicator). WilderRSI and RollingWindow are covered via
test_spy_short_reversal.py; this file is scoped to SimpleATR.
"""

import pytest

from strategy.indicators import SimpleATR


def _true_range(high, low, prev_close):
    if prev_close is None:
        return high - low
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def test_period_must_be_positive():
    with pytest.raises(ValueError):
        SimpleATR(0)


def test_not_ready_until_period_bars_seen():
    atr = SimpleATR(3)
    bars = [(101, 99), (102, 100), (103, 101)]
    for i, (h, l) in enumerate(bars):
        atr.update(h, l, (h + l) / 2)
        if i < 2:
            assert not atr.ready
            assert atr.value is None
    assert atr.ready
    assert atr.value is not None


def test_value_matches_plain_mean_of_true_ranges():
    # Deliberately not Wilder-smoothed (docs/STRATEGY.md "State and Warm-Up"):
    # value must be the unweighted mean of the trailing true ranges.
    atr = SimpleATR(3)
    bars = [(100, 95, 98), (99, 96, 97), (103, 98, 102), (105, 101, 104)]
    prev_close = None
    expected_trs = []
    for high, low, close in bars:
        atr.update(high, low, close)
        expected_trs.append(_true_range(high, low, prev_close))
        prev_close = close
    # Only the last 3 true ranges are in the window (period=3).
    assert atr.value == pytest.approx(sum(expected_trs[-3:]) / 3)


def test_finite_memory_evicts_oldest_true_range():
    # A huge first-bar true range must stop affecting ATR once it ages out
    # of the window — the whole point of a bounded, restart-reproducible
    # indicator rather than an exponentially-smoothed one.
    atr = SimpleATR(2)
    atr.update(high=1000, low=0, close=500)     # huge TR=1000, seeds prev_close
    atr.update(high=101, low=99, close=100)     # TR = max(2, |101-500|, |99-500|) = 401
    atr.update(high=101, low=99, close=100)     # TR = max(2, 1, 1) = 2; window now [401, 2]
    assert atr.value == pytest.approx((401 + 2) / 2)
