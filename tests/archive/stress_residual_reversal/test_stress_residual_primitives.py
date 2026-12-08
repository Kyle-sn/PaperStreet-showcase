"""
Hermetic tests for the stress_residual_reversal primitives. All synthetic: no
TWS, no DB, no cached equity data. They prove the primitives recover known
quantities and respect the timing rules (strictly lagged beta, trailing-only
percentile rank).
"""

import numpy as np
import pandas as pd
import pytest

from research.killed.stress_residual_reversal import primitives as p


def _index(n):
    return pd.bdate_range("2020-01-01", periods=n)


def _market(n, seed=0):
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(0, 0.01, n), index=_index(n))


# ----------------------------------------------------------------------
# Beta
# ----------------------------------------------------------------------

def test_rolling_beta_recovers_known_beta_and_blume_shrinks_it():
    n = 600
    mkt = _market(n)
    rng = np.random.default_rng(1)
    ret = pd.DataFrame({"A": 1.8 * mkt + rng.normal(0, 0.002, n)})
    raw = p.rolling_beta(ret, mkt, shrink=False)
    shr = p.rolling_beta(ret, mkt, shrink=True)
    assert raw["A"].iloc[-1] == pytest.approx(1.8, abs=0.05)
    assert shr["A"].iloc[-1] == pytest.approx(0.67 * raw["A"].iloc[-1] + 0.33)


def test_rolling_beta_is_strictly_lagged():
    """Changing day t's return must not change beta at t, only at t+1 onward."""
    n = 400
    mkt = _market(n)
    ret = pd.DataFrame({"A": 1.2 * mkt})
    t = 350
    base = p.rolling_beta(ret, mkt)
    bumped = ret.copy()
    bumped.iloc[t, 0] += 0.2
    after = p.rolling_beta(bumped, mkt)
    assert after["A"].iloc[t] == pytest.approx(base["A"].iloc[t])
    assert after["A"].iloc[t + 1] != pytest.approx(base["A"].iloc[t + 1])


def test_rolling_beta_requires_min_obs_and_handles_gaps():
    n = 500
    mkt = _market(n)
    ret = pd.DataFrame({"A": 1.0 * mkt})
    ret.iloc[100:200, 0] = np.nan
    b = p.rolling_beta(ret, mkt, window=252, min_obs=200)
    assert b["A"].iloc[:200].isna().all()  # not enough history yet
    # windows still containing part of the gap have < 200 valid pairs
    assert b["A"].iloc[260:350].isna().all()
    # once the gap has fully left the window the beta is defined again
    assert b["A"].iloc[460:].notna().all()


# ----------------------------------------------------------------------
# Residual returns
# ----------------------------------------------------------------------

def test_residual_returns_removes_market_component():
    n = 500
    mkt = _market(n)
    ret = pd.DataFrame({"A": 1.5 * mkt})
    beta = pd.DataFrame({"A": 1.5}, index=ret.index)
    assert p.residual_returns(ret, beta, mkt)["A"].abs().max() < 1e-12


def test_cumulative_residual_window_and_nan():
    r = pd.DataFrame({"A": [1.0, 2.0, np.nan, 4.0, 5.0, 6.0]}, index=_index(6))
    c = p.cumulative_residual(r, 3)
    assert c["A"].iloc[-1] == 15.0
    assert c["A"].iloc[:2].isna().all() and np.isnan(c["A"].iloc[3])


# ----------------------------------------------------------------------
# VIX percentile and exposure ramp
# ----------------------------------------------------------------------

def test_percentile_rank_uses_trailing_window_only():
    s = pd.Series(np.arange(1, 601, dtype=float), index=_index(600))  # strictly rising
    pr = p.trailing_percentile_rank(s, window=252)
    assert pr.iloc[:251].isna().all()
    assert pr.iloc[251:].eq(1.0).all()  # always the max of its trailing window
    # a spike far in the past that has left the window no longer matters
    s2 = s.copy()
    s2.iloc[0] = 1e9
    pr2 = p.trailing_percentile_rank(s2, window=252)
    assert pr2.iloc[-1] == pr.iloc[-1]


def test_percentile_rank_known_value():
    vals = np.concatenate([np.arange(1, 252, dtype=float), [126.0]])  # 251 values 1..251, then 126
    pr = p.trailing_percentile_rank(pd.Series(vals, index=_index(252)), window=252)
    assert pr.iloc[-1] == pytest.approx(126 / 252 + 0.0, abs=1 / 252 + 1e-12)


def test_exposure_scale_ramp_endpoints_and_clipping():
    s = pd.Series([0.0, 0.5, 0.7, 0.9, 1.0, np.nan])
    e = p.exposure_scale(s, lo=0.5, hi=0.9)
    assert e.iloc[:5].tolist() == pytest.approx([0.0, 0.0, 0.5, 1.0, 1.0])
    assert np.isnan(e.iloc[5])
    with pytest.raises(ValueError):
        p.exposure_scale(s, lo=0.9, hi=0.5)


# ----------------------------------------------------------------------
# Beta-neutral weights
# ----------------------------------------------------------------------

def _book(n=40, seed=3):
    rng = np.random.default_rng(seed)
    names = [f"S{i:02d}" for i in range(n)]
    return pd.Series(rng.normal(size=n), index=names), pd.Series(rng.uniform(0.8, 2.2, n), index=names)


@pytest.mark.parametrize("weighting", ["equal", "rank"])
def test_weights_are_beta_neutral_with_exact_gross_and_right_sides(weighting):
    score, beta = _book()
    w = p.beta_neutral_weights(score, beta, n_per_side=8, gross=50_000.0, weighting=weighting)
    assert len(w) == 16
    assert w.abs().sum() == pytest.approx(50_000.0)
    assert p.net_beta(w, beta) == pytest.approx(0.0, abs=1e-6)
    ordered = score.sort_values()
    assert set(w[w < 0].index) == set(ordered.index[:8])  # lowest scores short
    assert set(w[w > 0].index) == set(ordered.index[-8:])  # highest scores long


def test_rank_weighting_puts_most_extreme_name_largest():
    score, beta = _book()
    beta[:] = 1.0
    w = p.beta_neutral_weights(score, beta, n_per_side=5, weighting="rank")
    ordered = score.sort_values()
    assert w[ordered.index[-1]] == w[w > 0].max()
    assert w[ordered.index[0]] == w[w < 0].min()


def test_weights_drop_nan_and_reject_too_few_names():
    score, beta = _book(n=10)
    score.iloc[0] = np.nan
    beta.iloc[1] = np.nan
    w = p.beta_neutral_weights(score, beta, n_per_side=3)
    assert score.index[0] not in w.index and beta.index[1] not in w.index
    with pytest.raises(ValueError):
        p.beta_neutral_weights(score, beta, n_per_side=5)
    with pytest.raises(ValueError):
        p.beta_neutral_weights(score, beta, n_per_side=3, weighting="bogus")
