"""signal_study on synthetic panels: timing, accounting and the in-sample guard. No real returns."""

import numpy as np
import pandas as pd
import pytest

from research.killed.stress_residual_reversal import signal_study as ss

N_DAYS, N_NAMES = 700, 40


def _study(seed=0, mutate_from=None):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2018-01-01", periods=N_DAYS)
    cols = [f"S{i}" for i in range(N_NAMES)]
    mkt_r = rng.normal(0, 0.01, N_DAYS)
    betas = rng.uniform(0.6, 1.6, N_NAMES)
    r = mkt_r[:, None] * betas + rng.normal(0, 0.015, (N_DAYS, N_NAMES))
    close = pd.DataFrame(100 * np.cumprod(1 + r, axis=0), idx, cols)
    open_ = close.shift(1) * (1 + rng.normal(0, 0.002, (N_DAYS, N_NAMES)))
    open_.iloc[0] = close.iloc[0]
    mkt = pd.Series(100 * np.cumprod(1 + mkt_r), idx)
    vix = pd.Series(20 + 8 * np.sin(np.arange(N_DAYS) / 40) + rng.normal(0, 1, N_DAYS), idx)
    if mutate_from is not None:
        for df in (close, open_):
            df.iloc[mutate_from:] *= 1.5
    months = idx.to_series().groupby([idx.year, idx.month]).first()
    elig = pd.DataFrame(True, index=pd.DatetimeIndex(months.values), columns=cols)
    return ss.Study(open_, close, mkt, vix, elig)


def test_is_guard_blocks_oos_window():
    st = _study()
    with pytest.raises(ValueError, match="OOS is a one-shot"):
        st.run(3, 5, end=pd.Timestamp("2022-06-30"))


def test_no_lookahead_in_pnl():
    # Changing prices from day k on must not change P&L on any day before k - 1
    k = 500
    a, b = _study(), _study(mutate_from=k)
    ra, rb = a.run(3, 5, end=pd.Timestamp("2099-01-01"), oos=True), b.run(3, 5, end=pd.Timestamp("2099-01-01"), oos=True)
    cut = a.cal[k - 2]
    pd.testing.assert_series_equal(ra["net"][ra["net"].index <= cut], rb["net"][rb["net"].index <= cut])


def test_signal_book_is_beta_neutral_and_gross_one():
    # Each day's cohort is gross 1 and beta-neutral at the beta it was built with. The summed
    # book can be smaller than 1 gross because cohorts that hold a name on opposite sides net.
    st = _study()
    w = st.weights(3).iloc[300:]
    g = w.abs().sum(axis=1)
    assert ((g - 1).abs() < 1e-9).all()
    assert (w * st.beta.iloc[300:]).sum(axis=1).abs().max() < 1e-9
    assert (w.clip(lower=0) > 0).sum(axis=1).eq(10).all() and (w.clip(upper=0) < 0).sum(axis=1).eq(10).all()


def test_costs_scale_and_zero_exposure():
    st = _study()
    end = pd.Timestamp("2099-01-01")
    one, two = st.run(3, 5, cost_mult=1, end=end, oos=True), st.run(3, 5, cost_mult=2, end=end, oos=True)
    assert two["cost"].sum() == pytest.approx(2 * one["cost"].sum())
    flat = st.run(3, 5, lo=0.999, hi=1.0, end=end, oos=True)  # ramp never turns on
    assert flat["gross"].abs().max() < 0.2 * one["gross"].abs().max()


def test_cost_per_round_trip_matches_model():
    s = pd.Series([0.0, 1.0])
    assert ss.side_cost_bps(s).tolist() == pytest.approx([5.4, 8.4])


def test_slope_detects_planted_relation():
    rng = np.random.default_rng(1)
    x = pd.Series(rng.uniform(0, 1, 800))
    y = 0.001 * x + pd.Series(rng.normal(0, 0.002, 800))
    assert ss.newey_west_slope(y, x)["p_one_sided"] < 0.01
    assert ss.newey_west_slope(-y, x)["p_one_sided"] > 0.99


def test_deflated_sharpe_falls_with_more_trials():
    a = ss.deflated_sharpe(0.08, 1000, 0, 3, 1 + 1, 0.03)
    b = ss.deflated_sharpe(0.08, 1000, 0, 3, 100, 0.03)
    assert b < a


def _hedged_study():
    st = _study()
    st.mkt_open = st.mkt_close.shift(1).fillna(st.mkt_close.iloc[0])
    return st


def test_default_run_unchanged_by_sizing_and_hedge_options():
    st = _hedged_study()
    kw = dict(end=pd.Timestamp("2099-01-01"), oos=True)
    pd.testing.assert_series_equal(st.run(3, 5, **kw)["net"], st.run(3, 5, vol_target=None, hedge=False, **kw)["net"])


def test_sizing_never_levers_and_cuts_the_book():
    st = _hedged_study()
    kw = dict(end=pd.Timestamp("2099-01-01"), oos=True)
    r = st.run(3, 5, vol_target=0.001, **kw)  # target far below realized vol, so it must bind
    assert r["size_g"].max() <= 1.0 and r["size_g"].min() < 0.5
    assert r["gross_exposure"].max() <= st.run(3, 5, **kw)["gross_exposure"].max() + 1e-12


def test_hedge_keeps_beta_inside_bound_and_needs_spy_open():
    st = _hedged_study()
    kw = dict(end=pd.Timestamp("2099-01-01"), oos=True, conditioned=False)
    r = st.run(3, 5, hedge=True, **kw)
    ratio = (r["net_beta"].abs() / r["gross_exposure"]).replace([np.inf], np.nan).dropna()
    assert (ratio <= ss.HEDGE_BOUND + 1e-9).mean() > 0.99
    st.mkt_open = None
    with pytest.raises(ValueError, match="mkt_open"):
        st.run(3, 5, hedge=True, **kw)
