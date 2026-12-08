"""
Computational primitives for stress_residual_reversal (workflow sections 3 and 4).

Research-tier pandas/numpy only. Everything here is a pure function validated
on synthetic data (tests/archive/stress_residual_reversal/test_stress_residual_primitives.py); nothing loads real
returns and nothing computes a signal-to-forward-return relationship.

Timing convention: a function documented as "through t-1" returns, at row t, a
value computed only from rows before t. Callers apply `exposure_scale` to a
percentile rank already lagged one day, so a decision at the close of day t uses
information through day t-1's close or earlier, as the workflow requires.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

BLUME_RAW_WEIGHT = 0.67  # fixed constants (workflow 2.1 rule 7); not tuned


def rolling_beta(
    ret: pd.DataFrame,
    mkt_ret: pd.Series,
    window: int = 252,
    min_obs: int = 200,
    shrink: bool = True,
) -> pd.DataFrame:
    """Rolling OLS beta of each column of `ret` to `mkt_ret`, through t-1.

    Row t uses returns at t-window ... t-1 only. A pair of returns counts only if
    both are present; a window with fewer than `min_obs` valid pairs gives NaN.
    With `shrink`, applies Blume: 0.67 * raw + 0.33 * 1.
    """
    mkt = mkt_ret.reindex(ret.index)
    valid = ret.notna() & mkt.notna().to_numpy()[:, None]
    x = pd.DataFrame(np.repeat(mkt.to_numpy()[:, None], ret.shape[1], axis=1),
                     index=ret.index, columns=ret.columns).where(valid)
    y = ret.where(valid)

    def roll(df):
        return df.rolling(window, min_periods=1).sum()

    n = roll(valid.astype(float))
    sx, sy = roll(x), roll(y)
    sxy, sxx = roll(x * y), roll(x * x)
    var = sxx - sx * sx / n
    beta = (sxy - sx * sy / n) / var.where(var > 0)
    beta = beta.where(n >= min_obs)
    if shrink:
        beta = BLUME_RAW_WEIGHT * beta + (1 - BLUME_RAW_WEIGHT) * 1.0
    return beta.shift(1)


def residual_returns(ret: pd.DataFrame, beta_lagged: pd.DataFrame, mkt_ret: pd.Series) -> pd.DataFrame:
    """ret[i,t] - beta[i,t-1] * mkt_ret[t]. `beta_lagged` must already be through t-1."""
    return ret - beta_lagged.mul(mkt_ret.reindex(ret.index), axis=0)


def cumulative_residual(resid: pd.DataFrame, n: int) -> pd.DataFrame:
    """Sum of the last n residual returns ending at t (inclusive), NaN if any is missing."""
    return resid.rolling(n, min_periods=n).sum()


def trailing_percentile_rank(series: pd.Series, window: int = 252) -> pd.Series:
    """Fraction of the trailing `window` values (including today) at or below today's.

    Uses the trailing window only, never the full sample. Value at t is known at
    the close of t; shift by one before using it for a decision (see module doc).
    NaN until a full window exists.
    """
    def pct(a: np.ndarray) -> float:
        return float((a <= a[-1]).mean())

    return series.rolling(window, min_periods=window).apply(pct, raw=True)


def exposure_scale(pct_rank: pd.Series, lo: float = 0.5, hi: float = 0.9) -> pd.Series:
    """Linear ramp: 0 at or below `lo`, 1 at or above `hi`. NaN stays NaN."""
    if not lo < hi:
        raise ValueError("lo must be below hi")
    return ((pct_rank - lo) / (hi - lo)).clip(0.0, 1.0)


def beta_neutral_weights(
    score: pd.Series,
    beta: pd.Series,
    n_per_side: int,
    gross: float = 1.0,
    weighting: str = "equal",
) -> pd.Series:
    """Long the `n_per_side` highest scores, short the lowest, beta-neutral.

    Returns signed dollar weights summing in absolute value to `gross`. The short
    side is scaled so that sum(w * beta) == 0, then the book is rescaled to
    `gross`. Names with NaN score or beta are dropped. `weighting` is "equal" or
    "rank" (proportional to rank within the side, best name largest).
    """
    d = pd.DataFrame({"score": score, "beta": beta}).dropna()
    if len(d) < 2 * n_per_side:
        raise ValueError("not enough names for the requested book")
    d = d.sort_values("score")
    short, long = d.iloc[:n_per_side], d.iloc[-n_per_side:]

    def side_w(side: pd.DataFrame, best_first: pd.Index) -> pd.Series:
        if weighting == "equal":
            w = pd.Series(1.0, index=side.index)
        elif weighting == "rank":
            w = pd.Series(np.arange(1, len(side) + 1, dtype=float), index=best_first)
        else:
            raise ValueError("weighting must be 'equal' or 'rank'")
        return w / w.sum()

    wl = side_w(long, long.index)  # ascending score, so last (highest) gets the biggest rank weight
    ws = side_w(short, short.index[::-1])  # lowest score is the most extreme short
    bl, bs = float((wl * long.beta).sum()), float((ws * short.beta).sum())
    if bs <= 0 or bl <= 0:
        raise ValueError("side beta must be positive to beta-neutralize")
    ws = ws * (bl / bs)
    w = pd.concat([wl, -ws])
    return w * (gross / w.abs().sum())


def net_beta(weights: pd.Series, beta: pd.Series) -> float:
    """Dollar-weighted portfolio beta of a signed weight vector."""
    return float((weights * beta.reindex(weights.index)).sum())
