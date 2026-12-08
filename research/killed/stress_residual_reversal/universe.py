"""
Point-in-time universe construction for stress_residual_reversal (workflow section 2.1,
rules 3 to 8). Rule 2 (COMMON-only) is applied upstream when the pool is built
(`ibkr_daily_pull types`). Pure functions over panels; no forward returns are touched.

Timing: the set for month-start d uses rows strictly before d (data through the prior close).

Rule 5 ranks on IBKR close x volume. IBKR volume undercounts consolidated volume by a
name- and time-varying factor (cache dollar volume is 1.3x to 2.4x IBKR on the overlap), so the
rank is a noisy proxy; the mechanics check quantifies the overlap with the cache's own rank.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from research.killed.stress_residual_reversal.primitives import rolling_beta

K = 600
PRICE_FLOOR = 10.0
HISTORY = 504
LIQ_WINDOW = 252
MIN_VALID_FRAC = 0.95
BETA_WINDOW = 252
BETA_MIN_OBS = 200
TERCILE = 2 / 3
MIN_NAMES = 120


def month_starts(index: pd.DatetimeIndex) -> list[pd.Timestamp]:
    """First trading day of each calendar month in `index`."""
    s = pd.Series(index, index=index)
    return list(s.groupby([index.year, index.month]).first())


def raw_close(close: pd.DataFrame, split_factor: pd.DataFrame) -> pd.DataFrame:
    """Un-split a split-adjusted close. `split_factor[t]` is the product of
    split_to/split_from over splits executing after t (1.0 if none)."""
    return close * split_factor.reindex_like(close).fillna(1.0)


def build_universe(
    close: pd.DataFrame,
    dollar_volume: pd.DataFrame,
    raw_px: pd.DataFrame,
    mkt_close: pd.Series,
    *,
    k: int = K,
    history: int = HISTORY,
    price_floor: float = PRICE_FLOOR,
    beta_window: int = BETA_WINDOW,
    tercile: float = TERCILE,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (eligible, diag).

    `close` is split-adjusted with invalid bars (holiday placeholders, no trade) as NaN;
    `dollar_volume` is raw close x raw shares, NaN or 0 where invalid; `raw_px` is the unadjusted
    close. All share the date index of `mkt_close`. `eligible` is a bool frame indexed by
    month-start (names x months); `diag` holds the survivor count after each rule and whether
    rule 8 blocks new entries.
    """
    cal = mkt_close.index
    ret = close.pct_change(fill_method=None)
    beta = rolling_beta(ret, mkt_close.pct_change(), window=beta_window,
                        min_obs=BETA_MIN_OBS, shrink=True)  # row t uses returns through t-1
    valid = close.notna() & (dollar_volume > 0) & (raw_px > 0)
    n_hist = close.notna().cumsum().shift(1)  # valid bars strictly before t

    rows, diag = {}, []
    for d in month_starts(cal):
        if (start is not None and d < start) or (end is not None and d > end):
            continue
        pos = cal.get_loc(d)
        if pos < LIQ_WINDOW:
            continue
        w = cal[pos - LIQ_WINDOW:pos]
        v = valid.loc[w]
        r3 = (n_hist.loc[d] >= history) & (v.mean() >= MIN_VALID_FRAC)
        med_dv = dollar_volume.loc[w].where(v).median()
        pool = med_dv[r3].dropna()
        r5 = pool.rank(ascending=False, method="first") <= k
        s5 = pool.index[r5]
        r6 = raw_px.loc[w, s5].where(v[s5]).median() >= price_floor
        s6 = r6.index[r6]
        b = beta.loc[d, s6].dropna()
        cut = b.quantile(tercile) if len(b) else np.nan
        top = b.index[b >= cut] if len(b) else b.index
        rows[d] = pd.Series(True, index=top)
        diag.append(dict(date=d, r3=int(r3.sum()), r5=len(s5), r6=len(s6),
                         beta_ok=len(b), tercile=len(top), no_entries=len(top) < MIN_NAMES))
    eligible = pd.DataFrame(rows).T.reindex(columns=close.columns).fillna(False).astype(bool)
    return eligible, pd.DataFrame(diag).set_index("date")
