"""Synthetic-data tests for research/killed/stress_residual_reversal/universe.py."""

import numpy as np
import pandas as pd

from research.killed.stress_residual_reversal.universe import build_universe, month_starts, raw_close

N_DAYS = 900


def _panel(seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2015-01-01", periods=N_DAYS)
    mkt_ret = rng.normal(0, 0.01, N_DAYS)
    betas = np.linspace(0.3, 2.0, 30)
    names = [f"N{i:02d}" for i in range(30)]
    ret = mkt_ret[:, None] * betas[None, :] + rng.normal(0, 0.003, (N_DAYS, 30))
    px = 50 * np.exp(np.cumsum(ret, axis=0))
    close = pd.DataFrame(px, index=idx, columns=names)
    # dollar volume rises with the name index, so high-beta names are also the most liquid
    dv = pd.DataFrame(np.tile(1e6 * (1 + np.arange(30)), (N_DAYS, 1)), index=idx, columns=names)
    mkt = pd.Series(100 * np.exp(np.cumsum(mkt_ret)), index=idx)
    return close, dv, close.copy(), mkt, betas


def test_month_starts_first_trading_day():
    idx = pd.bdate_range("2020-01-01", "2020-03-31")
    ms = month_starts(idx)
    assert ms == [pd.Timestamp("2020-01-01"), pd.Timestamp("2020-02-03"), pd.Timestamp("2020-03-02")]


def test_rules_select_liquid_high_beta_names():
    close, dv, raw, mkt, _ = _panel()
    close["N29"] = np.nan  # no history: fails rule 3
    close.loc[close.index[:200], "N28"] = np.nan  # < 504 bars until late
    raw["N27"] = 5.0  # median raw close below the floor: fails rule 6
    elig, diag = build_universe(close, dv.where(close.notna()), raw, mkt, k=20, tercile=0.5,
                                start=close.index[700])
    last = elig.iloc[-1]
    assert not last["N29"] and not last["N27"]
    chosen = list(last.index[last])
    # top-half beta among the 20 liquid names that survive: all high-index names
    assert all(int(c[1:]) >= 10 for c in chosen)
    assert diag.iloc[-1].r5 <= 20 and diag.iloc[-1].no_entries  # tiny pool < 120


def test_split_adjusted_close_gives_raw_price_for_floor():
    close, dv, raw, mkt, _ = _panel()
    factor = pd.DataFrame(1.0, index=close.index, columns=close.columns)
    factor.loc[:close.index[400], "N10"] = 10.0  # 10:1 split after t=400
    r = raw_close(close, factor)
    assert np.isclose(r["N10"].iloc[0], close["N10"].iloc[0] * 10)
    assert np.isclose(r["N10"].iloc[-1], close["N10"].iloc[-1])


def test_no_lookahead_in_membership():
    close, dv, raw, mkt, _ = _panel()
    d = close.index[800]
    base, _ = build_universe(close, dv, raw, mkt, k=20, tercile=0.5, end=d)
    close2, dv2, raw2 = close.copy(), dv.copy(), raw.copy()
    close2.loc[d:] *= 3.0  # changing data on and after d must not change the set at d
    dv2.loc[d:] = 1.0
    raw2.loc[d:] = 1.0
    alt, _ = build_universe(close2, dv2, raw2, mkt, k=20, tercile=0.5, end=d)
    pd.testing.assert_series_equal(base.iloc[-1], alt.iloc[-1])
