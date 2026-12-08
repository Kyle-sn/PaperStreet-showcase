"""
The VX curve on development data for vix_roll_carry: merged Cboe contract settles, expiries, and
same-day VIX closes. Everything returned stops at the development end; the holdout is read only
as a trading calendar (dates, no prices), which bdays_to_expiry needs for contracts expiring
after the development end.

Handling decided at stage 2 (workflow 2.3):
- archive files take precedence over current-format files where both cover a (contract, date):
  the current-format files carry zero settles for every contract 2013-01-02 to 2013-05-17;
- expiry = published expiry for current-format contracts, last trade date for archive contracts;
  never the rule (holidays move it);
- decisions only on VX trade dates with a same-day VIX close.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from research.killed.vix_roll_carry.cboe_pull import INDEX_DIR, load_contracts

DEV_START = pd.Timestamp("2007-04-02")
DEV_END = pd.Timestamp("2020-12-31")


def load_curve(start: pd.Timestamp = DEV_START, end: pd.Timestamp = DEV_END):
    """(curve, vix, calendar).

    curve: one row per (date, contract) with settle > 0, columns date, contract, expiry, settle,
    open (NaN where no open traded), dates in [start, end].
    vix: VIX close per date in [start, end].
    calendar: every VX trade date in the raw store (dates only), for business-day counting.
    """
    raw = load_contracts()
    calendar = pd.DatetimeIndex(sorted(raw["Trade Date"].unique()))

    raw = raw[raw["Settle"] > 0].sort_values("source")  # "archive" < "current"
    raw = raw.drop_duplicates(["contract", "Trade Date"], keep="first")
    last_trade = raw.groupby(["source", "contract"])["Trade Date"].transform("max")
    raw["expiry"] = np.where(raw["source"] == "current", raw["published_expiry"], last_trade)
    raw["expiry"] = pd.to_datetime(raw["expiry"])

    curve = raw[(raw["Trade Date"] >= start) & (raw["Trade Date"] <= end)]
    curve = curve.rename(columns={"Trade Date": "date", "Settle": "settle", "Open": "open"})
    curve = curve[["date", "contract", "expiry", "settle", "open"]].copy()
    curve.loc[~(curve["open"] > 0), "open"] = np.nan
    curve = curve.sort_values(["date", "expiry"]).reset_index(drop=True)

    vix_file: Path = max(INDEX_DIR.glob("VIX_History_*.csv"))
    vix = pd.read_csv(vix_file, usecols=["DATE", "CLOSE"])
    vix.index = pd.to_datetime(vix.pop("DATE"), format="%m/%d/%Y")
    vix = vix["CLOSE"]
    vix = vix[(vix.index >= start) & (vix.index <= end)]
    return curve, vix, calendar


def bdays_to_expiry(dates: pd.Series, expiries: pd.Series, calendar: pd.DatetimeIndex) -> np.ndarray:
    """Number of VX trade dates d with date < d <= expiry."""
    cal = calendar.values
    return (np.searchsorted(cal, expiries.values, side="right")
            - np.searchsorted(cal, dates.values, side="right"))
