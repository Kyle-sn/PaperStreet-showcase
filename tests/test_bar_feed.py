"""
Tests for market_data/bar_feed.py::BarFeed.

No TWS connection: market_data is a stub object whose get_intraday_bars()
returns a fixed, injectable DataFrame.
"""

import pandas as pd
import pytest

from market_data.bar_feed import BAR_SECONDS, BarFeed


class StubMarketData:
    def __init__(self, df: pd.DataFrame):
        self.df = df
        self.calls = 0

    def get_intraday_bars(self, symbol, bar_size="5 mins", duration="2 D", what_to_show="TRADES"):
        self.calls += 1
        return self.df


def _bars(starts, close=100.0):
    """Build a 5-min-bar DataFrame with a UTC DatetimeIndex at the given bar
    *start* timestamps (strings), matching BarFeed's expected shape."""
    idx = pd.DatetimeIndex([pd.Timestamp(s, tz="UTC") for s in starts])
    return pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1000},
        index=idx,
    )


def test_rejects_non_intraday_bar_size():
    with pytest.raises(ValueError, match="intraday"):
        BarFeed(StubMarketData(_bars(["2026-01-01 09:30:00"])), "SPY", bar_size="1 day")


def test_drops_still_forming_bar():
    # A bar starting at 09:30 (5-min) ends at 09:35; "now" is 09:32, so it's
    # still forming and must not be emitted.
    df = _bars(["2026-01-01 09:30:00"])
    now = pd.Timestamp("2026-01-01 09:32:00", tz="UTC")
    feed = BarFeed(StubMarketData(df), "SPY", now_fn=lambda: now)
    assert feed.get_new_bars() == []


def test_emits_completed_bar_once():
    df = _bars(["2026-01-01 09:30:00"])
    now = pd.Timestamp("2026-01-01 09:36:00", tz="UTC")  # past 09:35 end + grace
    feed = BarFeed(StubMarketData(df), "SPY", now_fn=lambda: now)

    first = feed.get_new_bars()
    assert len(first) == 1
    assert first[0]["bar_end"] == pd.Timestamp("2026-01-01 09:35:00", tz="UTC")
    assert feed.stale is False

    # Re-polling with the same trailing window must not re-emit it.
    second = feed.get_new_bars()
    assert second == []
    assert feed.stale is True


def test_emits_multiple_new_bars_in_order():
    df = _bars(["2026-01-01 09:30:00", "2026-01-01 09:35:00", "2026-01-01 09:40:00"])
    now = pd.Timestamp("2026-01-01 09:46:00", tz="UTC")
    feed = BarFeed(StubMarketData(df), "SPY", now_fn=lambda: now)

    bars = feed.get_new_bars()
    assert [b["datetime"] for b in bars] == list(df.index)
    assert feed.cursor == pd.Timestamp("2026-01-01 09:45:00", tz="UTC")


def test_set_cursor_skips_already_covered_bars():
    df = _bars(["2026-01-01 09:30:00", "2026-01-01 09:35:00"])
    now = pd.Timestamp("2026-01-01 09:41:00", tz="UTC")
    feed = BarFeed(StubMarketData(df), "SPY", now_fn=lambda: now)
    feed.set_cursor(pd.Timestamp("2026-01-01 09:35:00", tz="UTC"))  # warm-up already covered 09:30

    bars = feed.get_new_bars()
    assert len(bars) == 1
    assert bars[0]["datetime"] == pd.Timestamp("2026-01-01 09:35:00", tz="UTC")


def test_seconds_until_next_bar_end_is_capped():
    now = pd.Timestamp("2026-01-01 09:30:00", tz="UTC")
    feed = BarFeed(StubMarketData(_bars(["2026-01-01 09:20:00"])), "SPY",
                   bar_size="1 hour", now_fn=lambda: now)
    assert feed.seconds_until_next_bar_end(cap=60) == 60


def test_seconds_until_next_bar_end_reflects_true_gap_when_under_cap():
    now = pd.Timestamp("2026-01-01 09:34:50", tz="UTC")
    feed = BarFeed(StubMarketData(_bars(["2026-01-01 09:30:00"])), "SPY",
                   bar_size="5 mins", grace_seconds=5, now_fn=lambda: now)
    # Next boundary is 09:35:00 (10s away) + 5s grace = 15s, well under the cap.
    assert feed.seconds_until_next_bar_end(cap=60) == pytest.approx(15.0)


def test_bar_seconds_table_matches_supported_sizes():
    assert BAR_SECONDS["5 mins"] == 300
    assert BAR_SECONDS["1 hour"] == 3600
