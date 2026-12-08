"""
market_calendar.py

Hand-maintained NYSE calendar for the two canary harness strategies'
intraday scheduling. This is
deliberately not a generic exchange-calendar dependency — it hardcodes only
the small set of facts both canaries actually need: which trading days close
early (1:00 PM ET instead of 4:00 PM ET) and therefore need an earlier
flatten, and the fixed 10-minutes-before-close MKT flatten offset (MKT, not
MOC -- see FLATTEN_MINUTES_BEFORE_CLOSE).

`NYSE_HOLIDAYS` is not itself consulted by either canary — IBKR simply never
delivers a bar on a holiday, so both strategies are naturally idle then. It
is kept here anyway as the documented source of truth for what a trading day
is, for code that does need to tell a holiday apart from a stale/missing
feed (e.g. expected_bar_count, used by the EOD check and the parity job).

Maintenance: covers 2026-2027. NYSE publishes each year's holiday/early-close
calendar well in advance (https://www.nyse.com/markets/hours-calendars) —
extend both sets by hand before trading into an uncovered year. A canary
running past the last covered year still trades correctly on every ordinary
day; the only risk is an unflagged early close using the wrong (too-late)
flatten time, which `session_close`/`flatten_time` cannot detect on their own
and will silently fall back to a regular 4:00 PM close.
"""

from __future__ import annotations

import datetime

import pandas as pd

# Trading window both canaries confine their action points/entries to
# (canary_metronome's action points, canary_zrevert's entry gate).
ACTION_WINDOW_START = datetime.time(10, 0)
ACTION_WINDOW_END = datetime.time(15, 30)

# Regular and early session-close times (ET).
REGULAR_CLOSE = datetime.time(16, 0)
EARLY_CLOSE = datetime.time(13, 0)

# Minutes before session close that the EOD flatten fires, as a MKT order on
# both regular and early-close days. Not MOC: MOC's exchange cutoff
# (~15:50-15:59 ET) is easy to miss with ~60s loop slop.
# This is the *bar* time the strategy reacts to, not the order time: without a
# real-time API subscription a 5-minute bar reaches the engine ~16 minutes
# after it starts (docs/IBKR_NOTES.md), so the 15:35 bar is acted on at ~15:51
# and fills before the 16:00 close. Must stay at or after
# ACTION_WINDOW_END + one bar so the last action point is not pre-empted.
FLATTEN_MINUTES_BEFORE_CLOSE = 25

# NYSE regular session open (ET). Distinct from ACTION_WINDOW_START (10:00) --
# this is the opening bell, used by expected_bar_count() below to size a full
# session, and by canary_metronome's own 09:30 daily-probe bar.
SESSION_OPEN = datetime.time(9, 30)

# Minutes after session close that the EOD invariant check runs
# (16:20 ET on a regular day, inside the 16:30 ET engine-stop window -- see
# risk/eod_checks.py). Must exceed the historical-bar delay: without a
# real-time API data subscription IBKR serves each 5-minute bar ~11 minutes
# after it closes (docs/IBKR_NOTES.md), so the day's last bar is not in the
# cache until ~16:11 ET.
EOD_CHECK_MINUTES_AFTER_CLOSE = 20

# Full-day NYSE closures, hand-maintained (see module docstring).
NYSE_HOLIDAYS: frozenset[datetime.date] = frozenset({
    # 2026
    datetime.date(2026, 1, 1),   # New Year's Day
    datetime.date(2026, 1, 19),  # Martin Luther King Jr. Day
    datetime.date(2026, 2, 16),  # Washington's Birthday
    datetime.date(2026, 4, 3),   # Good Friday
    datetime.date(2026, 5, 25),  # Memorial Day
    datetime.date(2026, 6, 19),  # Juneteenth
    datetime.date(2026, 7, 3),   # Independence Day (observed; July 4 is a Saturday)
    datetime.date(2026, 9, 7),   # Labor Day
    datetime.date(2026, 11, 26), # Thanksgiving
    datetime.date(2026, 12, 25), # Christmas
    # 2027
    datetime.date(2027, 1, 1),   # New Year's Day
    datetime.date(2027, 1, 18),  # Martin Luther King Jr. Day
    datetime.date(2027, 2, 15),  # Washington's Birthday
    datetime.date(2027, 3, 26),  # Good Friday
    datetime.date(2027, 5, 31),  # Memorial Day
    datetime.date(2027, 6, 18),  # Juneteenth (observed; June 19 is a Saturday)
    datetime.date(2027, 7, 5),   # Independence Day (observed; July 4 is a Sunday)
    datetime.date(2027, 9, 6),   # Labor Day
    datetime.date(2027, 11, 25), # Thanksgiving
    datetime.date(2027, 12, 24), # Christmas (observed; Dec 25 is a Saturday)
})

# Early-close (1:00 PM ET) sessions, hand-maintained. Day-after-Thanksgiving
# is an early close every year; Christmas Eve is an early close only when
# Dec 24 is itself a trading day (not a weekend and not the Christmas
# holiday's own observed date, e.g. 2027 below, where Christmas is observed
# on Dec 24 and so is a full closure, not an early close).
NYSE_EARLY_CLOSES: frozenset[datetime.date] = frozenset({
    datetime.date(2026, 11, 27),  # day after Thanksgiving
    datetime.date(2026, 12, 24),  # Christmas Eve
    datetime.date(2027, 11, 26),  # day after Thanksgiving
    # No 2027 Christmas Eve entry: Dec 24, 2027 is Christmas's own observed
    # holiday (full closure, see NYSE_HOLIDAYS above), not an early close.
})


def is_trading_day(d: datetime.date) -> bool:
    """True if NYSE is open at all on `d` (not a weekend, not a holiday)."""
    return d.weekday() < 5 and d not in NYSE_HOLIDAYS


def session_close(d: datetime.date) -> datetime.time:
    """Session close time (ET) for `d`: 1:00 PM on a known early-close day,
    4:00 PM otherwise. Does not itself check `is_trading_day` — a strategy
    only ever calls this with a date it already has a real bar for, which by
    construction was a trading day (IBKR doesn't deliver bars on a holiday)."""
    return EARLY_CLOSE if d in NYSE_EARLY_CLOSES else REGULAR_CLOSE


def flatten_time(d: datetime.date) -> datetime.time:
    """Time (ET) at which the EOD flatten should fire on `d`:
    `FLATTEN_MINUTES_BEFORE_CLOSE` minutes before that day's session close."""
    close_dt = datetime.datetime.combine(d, session_close(d))
    return (close_dt - datetime.timedelta(minutes=FLATTEN_MINUTES_BEFORE_CLOSE)).time()


def eod_check_time(d: datetime.date) -> datetime.time:
    """Time (ET) at which the EOD invariant check should run on `d`:
    `EOD_CHECK_MINUTES_AFTER_CLOSE` minutes after that day's session close."""
    close_dt = datetime.datetime.combine(d, session_close(d))
    return (close_dt + datetime.timedelta(minutes=EOD_CHECK_MINUTES_AFTER_CLOSE)).time()


def action_points(interval_minutes: int = 30) -> tuple[datetime.time, ...]:
    """Every `interval_minutes` mark from ACTION_WINDOW_START to
    ACTION_WINDOW_END inclusive (12 points at the default 30-minute/
    10:00-15:30 window). Shared by canary_metronome's own action schedule and
    the EOD invariant check that verifies the day's actual action
    count against it -- one source of truth so the two can't silently drift
    apart."""
    anchor = datetime.date(2000, 1, 1)  # arbitrary; only the time-of-day matters
    t = datetime.datetime.combine(anchor, ACTION_WINDOW_START)
    end = datetime.datetime.combine(anchor, ACTION_WINDOW_END)
    times = []
    while t <= end:
        times.append(t.time())
        t += datetime.timedelta(minutes=interval_minutes)
    return tuple(times)


def expected_bar_count(d: datetime.date, bar_seconds: int) -> int:
    """Expected number of completed intraday bars of `bar_seconds` size for
    the regular RTH session on `d` (`SESSION_OPEN` to that day's
    `session_close`). Shared by the EOD invariant check and the nightly
    parity job's bar-coverage
    check -- one source of truth for "how many bars should today have
    produced" so the two can't silently disagree."""
    open_dt = datetime.datetime.combine(d, SESSION_OPEN)
    close_dt = datetime.datetime.combine(d, session_close(d))
    return int((close_dt - open_dt).total_seconds() // bar_seconds)


def to_et(value) -> pd.Timestamp:
    """Coerce a bar's `datetime` value to a tz-aware America/New_York Timestamp.

    Live bars (`market_data/bar_feed.py::BarFeed`, `run_live.py::warm_up_strategy`)
    always carry a tz-aware UTC Timestamp (intraday `formatDate=2`); this just
    converts. A naive value (e.g. a backtest DataFrame that hasn't been
    tz-localized) is assumed to already be in ET and is localized rather than
    converted, so a caller never crashes on `tz_convert` against naive input.
    """
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize("America/New_York")
    return ts.tz_convert("America/New_York")
