"""
Tests for utils/market_calendar.py:
the hand-maintained NYSE holiday/early-close table and the flatten-time/
timezone helpers both canary strategies schedule off of.
"""

import datetime

import pandas as pd

from utils import market_calendar


def test_regular_weekday_is_a_trading_day():
    assert market_calendar.is_trading_day(datetime.date(2026, 9, 30))  # a Wednesday


def test_weekend_is_not_a_trading_day():
    assert not market_calendar.is_trading_day(datetime.date(2026, 10, 3))   # Saturday
    assert not market_calendar.is_trading_day(datetime.date(2026, 10, 4))   # Sunday


def test_known_holiday_is_not_a_trading_day():
    assert not market_calendar.is_trading_day(datetime.date(2026, 12, 25))  # Christmas
    assert not market_calendar.is_trading_day(datetime.date(2026, 7, 3))    # July 4 observed


def test_holidays_and_early_closes_are_disjoint():
    # A full closure can never also be an early-close session — catches a
    # future hand-edit that double-books a date (e.g. an observed-holiday
    # shift that lands on what used to be a plain Christmas Eve early close).
    assert market_calendar.NYSE_HOLIDAYS.isdisjoint(market_calendar.NYSE_EARLY_CLOSES)


def test_regular_day_session_close_and_flatten():
    d = datetime.date(2026, 9, 30)
    assert market_calendar.session_close(d) == datetime.time(16, 0)
    assert market_calendar.flatten_time(d) == datetime.time(15, 35)


def test_early_close_day_session_close_and_flatten():
    d = datetime.date(2026, 11, 27)  # day after Thanksgiving
    assert market_calendar.session_close(d) == datetime.time(13, 0)
    assert market_calendar.flatten_time(d) == datetime.time(12, 35)


def test_2027_christmas_eve_is_a_full_holiday_not_an_early_close():
    # Dec 25 2027 is a Saturday, so Christmas is observed Dec 24 (a full
    # closure) rather than Dec 24 being its usual early-close session.
    d = datetime.date(2027, 12, 24)
    assert not market_calendar.is_trading_day(d)
    assert d not in market_calendar.NYSE_EARLY_CLOSES


def test_action_window_bounds():
    assert market_calendar.ACTION_WINDOW_START == datetime.time(10, 0)
    assert market_calendar.ACTION_WINDOW_END == datetime.time(15, 30)


def test_to_et_converts_tz_aware_utc():
    ts = pd.Timestamp("2026-09-30T13:30:00", tz="UTC")  # 09:30 ET (EDT, UTC-4)
    et = market_calendar.to_et(ts)
    assert et.tzinfo is not None
    assert et.time() == datetime.time(9, 30)


def test_to_et_localizes_naive_value_as_already_et():
    et = market_calendar.to_et("2026-09-30 10:00:00")
    assert et.time() == datetime.time(10, 0)
    assert str(et.tzinfo) or et.tzinfo is not None


# ---------------------------------------------------------------------------
# eod_check_time / action_points / expected_bar_count
# ---------------------------------------------------------------------------

def test_eod_check_time_regular_day():
    assert market_calendar.eod_check_time(datetime.date(2026, 9, 30)) == datetime.time(16, 20)


def test_eod_check_time_early_close_day():
    d = datetime.date(2026, 11, 27)  # day after Thanksgiving
    assert market_calendar.eod_check_time(d) == datetime.time(13, 20)


def test_action_points_default_interval():
    points = market_calendar.action_points()
    assert points[0] == datetime.time(10, 0)
    assert points[-1] == datetime.time(15, 30)
    assert len(points) == 12


def test_action_points_custom_interval():
    points = market_calendar.action_points(interval_minutes=60)
    assert points == (
        datetime.time(10, 0), datetime.time(11, 0), datetime.time(12, 0),
        datetime.time(13, 0), datetime.time(14, 0), datetime.time(15, 0),
    )


def test_expected_bar_count_regular_day_5min_bars():
    # 9:30-16:00 = 390 minutes / 5 = 78 bars.
    assert market_calendar.expected_bar_count(datetime.date(2026, 9, 30), 300) == 78


def test_expected_bar_count_early_close_day_5min_bars():
    # 9:30-13:00 = 210 minutes / 5 = 42 bars.
    d = datetime.date(2026, 11, 27)
    assert market_calendar.expected_bar_count(d, 300) == 42
