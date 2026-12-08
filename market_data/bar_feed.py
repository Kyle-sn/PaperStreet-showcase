"""
bar_feed.py

Live intraday bar cursor built on top of MarketDataService.get_intraday_bars.

The daily path polls the single latest *daily* bar (run_live.py::get_latest_bar)
— harmless to re-fetch, since a daily bar only changes once a day. An intraday
strategy polling every ~60s needs two things daily polling doesn't:

1. A still-forming bar must never reach the strategy. IBKR's trailing window
   includes the bar currently accumulating; it has to be dropped, not just
   the newest-looking row taken naively.
2. A completed bar must be emitted to the strategy exactly once. Polling on a
   cadence shorter than the bar size will see the same completed bar several
   times before the next one closes.

BarFeed owns both: each poll fetches the trailing window, drops any bar whose
end time hasn't yet passed (with a small grace period for IBKR's own
publishing lag), and tracks a cursor (the last emitted bar's end time) so only
bars strictly newer than it are returned — in order, advancing the cursor as
it goes.
"""

from __future__ import annotations

import pandas as pd

from utils.log_config import setup_logger

logger = setup_logger(__name__)

# Bars are keyed by their *end* time for completeness checks; IBKR's DataFrame
# index (and BarFeed's own "datetime" field) is the bar *start*. The bar size
# in seconds is needed to compute the end and is the only intraday granularity
# IBKR itself supports via reqHistoricalData.
BAR_SECONDS = {
    "1 min": 60,
    "5 mins": 300,
    "15 mins": 900,
    "30 mins": 1800,
    "1 hour": 3600,
}


class BarFeed:
    """Emits each completed intraday bar for one symbol exactly once.

    Parameters
    ----------
    market_data : MarketDataService
        Used to fetch the trailing window each poll.
    symbol : str
    bar_size : str
        One of BAR_SECONDS's keys. Daily/weekly/monthly bar sizes are out of
        scope — the existing get_latest_bar daily-polling path in run_live.py
        already handles those and needs no cursor (a daily bar is only ever
        seen once per calendar day regardless).
    duration : str
        IBKR lookback window per request. Must be long enough to reliably
        cover the gap between polls even after a missed iteration or two;
        "2 D" is a generous default for 5-min bars.
    grace_seconds : float
        Extra delay past a bar's nominal end before treating it as complete,
        absorbing IBKR's own publishing lag.
    now_fn : callable, optional
        Returns the current tz-aware UTC Timestamp. Injectable for tests.
    """

    def __init__(self, market_data, symbol: str, bar_size: str = "5 mins",
                what_to_show: str = "TRADES", duration: str = "2 D",
                grace_seconds: float = 5.0, now_fn=None):
        if bar_size not in BAR_SECONDS:
            raise ValueError(
                f"BarFeed only supports intraday bar sizes {sorted(BAR_SECONDS)}, got {bar_size!r}"
            )
        self.market_data = market_data
        self.symbol = symbol
        self.bar_size = bar_size
        self.what_to_show = what_to_show
        self.duration = duration
        self.grace_seconds = grace_seconds
        self.bar_seconds = BAR_SECONDS[bar_size]
        self._now_fn = now_fn or (lambda: pd.Timestamp.now(tz="UTC"))
        # Last emitted bar's end time. None until either get_new_bars() emits
        # something or set_cursor() is called explicitly (warm-up).
        self.cursor: pd.Timestamp | None = None
        # True when the most recent get_new_bars() call found nothing new —
        # read by the live loop to notice a feed that's gone quiet.
        self.stale = False

    def set_cursor(self, bar_end: pd.Timestamp) -> None:
        """Resume from a prior bar's end time (warm-up) so the next
        get_new_bars() call only returns bars strictly after it."""
        self.cursor = bar_end

    def get_new_bars(self) -> list[dict]:
        """Fetch the trailing window and return completed bars strictly newer
        than the cursor, oldest first, advancing the cursor past the newest
        one returned. Each dict has datetime (bar start), bar_end, open, high,
        low, close, volume.
        """
        df = self.market_data.get_intraday_bars(
            self.symbol, bar_size=self.bar_size, duration=self.duration,
            what_to_show=self.what_to_show,
        )
        now = self._now_fn()
        grace = pd.Timedelta(seconds=self.grace_seconds)
        span = pd.Timedelta(seconds=self.bar_seconds)

        candidates = []
        for idx, row in df.iterrows():
            bar_end = idx + span
            if bar_end > now - grace:
                continue  # still forming (or not yet past the grace window)
            if self.cursor is not None and bar_end <= self.cursor:
                continue  # already emitted
            candidates.append((bar_end, idx, row))

        candidates.sort(key=lambda t: t[0])
        new_bars = []
        for bar_end, idx, row in candidates:
            new_bars.append({
                "datetime": idx,
                "bar_end": bar_end,
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "volume": row["volume"],
            })
            self.cursor = bar_end

        self.stale = not new_bars
        if self.stale:
            logger.info(f"BarFeed|symbol={self.symbol}|no new completed bars this poll")
        return new_bars

    def seconds_until_next_bar_end(self, cap: float = 60.0) -> float:
        """Seconds until the next bar boundary completes (plus grace), capped
        at `cap` so a caller sleeping on this never oversleeps past the
        regular heartbeat cadence (docs/DEPLOYMENT.md's liveness signal)."""
        now = self._now_fn()
        epoch = now.timestamp()
        next_boundary = (epoch // self.bar_seconds + 1) * self.bar_seconds
        return min(cap, max(0.0, next_boundary - epoch + self.grace_seconds))
