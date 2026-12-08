"""Hermetic tests for the treasury_auction_cycle study engine: synthetic series only."""

import numpy as np
import pandas as pd
import pytest

from research.killed.treasury_auction_cycle import study
from research.killed.treasury_auction_cycle.zn_series import POINT_VALUE, attach_pnl

IDX = pd.bdate_range("2015-01-05", periods=40)


def _front(roll_at=20, a_extra=2):
    """Contract A is front until `roll_at`, B after. A keeps settling `a_extra` days past it."""
    sym = ["A"] * roll_at + ["B"] * (len(IDX) - roll_at)
    rows = []
    for i, d in enumerate(IDX):
        if i < roll_at + a_extra:
            rows.append(("A", d, 100.0 + 0.1 * i, True))
        if i >= roll_at - 2:
            rows.append(("B", d, 99.0 + 0.2 * i, True))  # B trades at a different level than A
    st = pd.DataFrame(rows, columns=["symbol", "d", "price", "good"])
    return attach_pnl(pd.DataFrame({"symbol": sym}, index=IDX), st), st


def _events(rows):
    return study.Events(pd.DataFrame(rows, columns=["cluster", "auc_i", "last_i", "ann_i"])
                        .assign(first_auction=pd.NaT, last_auction=pd.NaT))


def test_pnl_has_no_jump_across_a_roll():
    f, _ = _front()
    d = f.index[20]
    assert bool(f.rolled[d])
    # on the roll day the held contract is still A: its own change, not the A to B level gap
    assert f.dpnl[d] == pytest.approx(0.1 * POINT_VALUE)
    assert f.dpnl[f.index[21]] == pytest.approx(0.2 * POINT_VALUE)


def test_missing_settle_raises_instead_of_becoming_zero():
    f, st = _front()
    st = st[~((st.symbol == "B") & (st.d == IDX[25]))]
    with pytest.raises(ValueError):
        attach_pnl(pd.DataFrame({"symbol": f.symbol}, index=IDX), st)


def test_positions_place_legs_by_k_and_j():
    t = pd.DataFrame({"entry_i": [8], "last_i": [12], "end_i": [14]})
    pos = study.positions(t, 30, j=2)
    assert list(np.flatnonzero(pos < 0)) == [8, 9, 10, 11]
    assert list(np.flatnonzero(pos > 0)) == [12, 13]
    assert study.positions(t.assign(end_i=12), 30, j=0).max() == 0


def test_cost_sides_entry_exit_and_roll_inside():
    f, _ = _front(roll_at=20)
    t = pd.DataFrame({"entry_i": [17], "last_i": [23], "end_i": [23]})
    sim = study.simulate(f, study.positions(t, len(f), 0))
    assert sim.sides[IDX[17]] == 1          # open
    assert sim.sides[IDX[20]] == 2          # rolled while short: close old, open new
    assert sim.sides[IDX[23]] == 1          # cover
    assert sim.sides.sum() == 4
    assert sim.cost.sum() == pytest.approx(4 * study.COST_PER_SIDE)


def test_event_pnl_matches_daily_series_with_roll_on_switch_day():
    f, _ = _front(roll_at=20)
    t = pd.DataFrame({"entry_i": [15], "last_i": [20], "end_i": [23]})  # roll lands on the switch day
    ep = study.event_pnl(f, t, j=3)
    sim = study.simulate(f, study.positions(t, len(f), 3))
    assert sim.net.sum() == pytest.approx(ep.net.iloc[0])
    assert sim.sides.sum() == ep.sides.iloc[0] == 4


def test_event_pnl_matches_series_for_roll_strictly_inside_both_legs():
    f, _ = _front(roll_at=18)
    t = pd.DataFrame({"entry_i": [10], "last_i": [16], "end_i": [22]})
    ep = study.event_pnl(f, t, j=6)
    sim = study.simulate(f, study.positions(t, len(f), 6))
    assert sim.net.sum() == pytest.approx(ep.net.iloc[0])


def test_short_leg_gains_when_price_falls():
    f, _ = _front()
    f = f.assign(dpnl=-100.0)
    t = pd.DataFrame({"entry_i": [3], "last_i": [8], "end_i": [8]})
    assert study.event_pnl(f, t, 0).gross.iloc[0] == pytest.approx(500.0)


def test_usable_drops_events_that_do_not_fit_and_pit_filter():
    ev = _events([("mid", 10, 12, 7), ("end", 30, 32, 29), ("mid", 38, 39, 30)])
    assert len(study.usable(ev, k=2, j=0, n=40)) == 3
    assert len(study.usable(ev, k=2, j=4, n=40)) == 2          # last event runs past the sample
    pit = study.usable(ev, k=3, j=0, n=40, pit_only=True)
    assert list(pit.auc_i) == [10, 38]                         # event 2 was announced 1 day ahead


def test_placebo_keeps_window_lengths_and_avoids_auction_days(monkeypatch):
    n = 400
    idx = pd.bdate_range("2012-01-02", periods=n)
    flags = np.zeros(n, dtype=int)
    flags[::17] = 1
    monkeypatch.setattr(study, "auction_day_flags", lambda days: flags)
    # P&L is huge on auction days and zero elsewhere: a window touching one would show it
    dpnl = np.where(flags == 1, 5000.0, 0.0)
    f = pd.DataFrame({"dpnl": dpnl, "rolled": False}, index=idx)
    t = pd.DataFrame({"entry_i": [18, 120], "last_i": [21, 123], "end_i": [21, 123]})
    tot = study.placebo(f, t, j=0, n_draws=200, seed=1)
    assert np.all(tot == pytest.approx(-2 * 2 * study.COST_PER_SIDE))   # 2 events, 2 sides, no P&L


def test_placebo_post_leg_length_and_roll_cost(monkeypatch):
    n = 300
    idx = pd.bdate_range("2012-01-02", periods=n)
    monkeypatch.setattr(study, "auction_day_flags", lambda days: np.zeros(n, dtype=int))
    f = pd.DataFrame({"dpnl": 10.0, "rolled": False}, index=idx)
    t = pd.DataFrame({"entry_i": [10], "last_i": [14], "end_i": [16]})   # 4 short days, 2 long days
    tot = study.placebo(f, t, j=2, n_draws=50, seed=2)
    assert np.all(tot == pytest.approx(-4 * 10 + 2 * 10 - 4 * study.COST_PER_SIDE))


def test_unconditional_short_arithmetic():
    f = pd.DataFrame({"dpnl": [10.0, -30.0, 20.0, 0.0]}, index=IDX[:4])   # mean 0
    t = pd.DataFrame({"entry_i": [1], "last_i": [3], "end_i": [3]})
    assert study.unconditional_short(f, t, 0) == pytest.approx(-2 * study.COST_PER_SIDE)
    f2 = f.assign(dpnl=[-10.0] * 4)                                          # steady decline
    assert study.unconditional_short(f2, t, 0) == pytest.approx(10 * 2 - 2 * study.COST_PER_SIDE)


def test_holdout_is_unreachable():
    with pytest.raises(ValueError):
        study.development_front(end=pd.Timestamp("2021-07-01"))


def test_unlogged_run_is_refused(tmp_path, monkeypatch):
    led = tmp_path / "L.md"
    led.write_text("| 1 | 2026-10-15 | x |\n")
    monkeypatch.setattr(study, "LEDGER", led)
    study.require_ledger_row(1)
    with pytest.raises(SystemExit):
        study.require_ledger_row(2)
    led.write_text("| 3 | 2026-10-15 | `study.py --ledger-row 3` |\n")
    study.require_ledger_row(3, "study.py")
    with pytest.raises(SystemExit):         # a row that logs a different script cannot unlock this one
        study.require_ledger_row(3, "refine.py")


def test_anchor_on_a_non_trading_day_is_dropped_not_shifted(monkeypatch):
    days = pd.DatetimeIndex(pd.bdate_range("2020-02-24", periods=6)).delete(3)  # no 2020-02-27
    a = pd.DataFrame({
        "ym": [pd.Period("2020-02"), pd.Period("2020-03")], "cluster": ["end", "mid"],
        "first_auction": pd.to_datetime(["2020-02-25", "2020-02-28"]),
        "last_auction": pd.to_datetime(["2020-02-27", "2020-02-28"]),
        "announce": pd.to_datetime(["2020-02-20", "2020-02-24"])})
    monkeypatch.setattr(study, "anchors", lambda: a)
    ev = study.build_events(days)
    assert list(ev.table.cluster) == ["mid"] and list(ev.dropped.cluster) == ["end"]
    assert ev.table.auc_i.iloc[0] == list(days).index(pd.Timestamp("2020-02-28"))


def test_local_placebo_keeps_lengths_avoids_auction_days_and_counts_unusable(monkeypatch):
    n = 120
    idx = pd.bdate_range("2012-01-02", periods=n)
    flags = np.zeros(n, dtype=int)
    flags[[30, 31, 32]] = 1                      # one auction cluster
    flags[[3, 4]] = 1                            # another, so the first event has few safe shifts
    monkeypatch.setattr(study, "auction_day_flags", lambda days: flags)
    dpnl = np.where(flags == 1, 7000.0, 0.0)     # a window touching an auction day would show
    f = pd.DataFrame({"dpnl": dpnl, "rolled": False}, index=idx)
    t = pd.DataFrame({"entry_i": [28, 70], "last_i": [32, 74], "end_i": [32, 74]})
    means, unused = study.local_placebo(f, t, j=0, n_draws=100, seed=3)
    assert unused == 0
    assert np.all(means == pytest.approx(-2 * study.COST_PER_SIDE))     # zero P&L, 2 sides each


def test_local_placebo_reports_events_with_no_valid_shift(monkeypatch):
    n = 40
    idx = pd.bdate_range("2012-01-02", periods=n)
    monkeypatch.setattr(study, "auction_day_flags", lambda days: np.ones(n, dtype=int))  # all days
    f = pd.DataFrame({"dpnl": 1.0, "rolled": False}, index=idx)
    t = pd.DataFrame({"entry_i": [10], "last_i": [14], "end_i": [14]})
    means, unused = study.local_placebo(f, t, j=0, n_draws=5)
    assert unused == 1 and np.all(means == 0)


def test_local_placebo_shift_is_bounded(monkeypatch):
    n = 200
    idx = pd.bdate_range("2012-01-02", periods=n)
    monkeypatch.setattr(study, "auction_day_flags", lambda days: np.zeros(n, dtype=int))
    ramp = pd.DataFrame({"dpnl": np.arange(n, dtype=float), "rolled": False}, index=idx)
    t = pd.DataFrame({"entry_i": [100], "last_i": [103], "end_i": [103]})   # 3 short days
    means, _ = study.local_placebo(ramp, t, j=0, n_draws=400, seed=5, max_shift=4)
    # short P&L over days s+1..s+3 is -(3s + 6): shifts of +-1..4 give s in [96, 104] excluding 100
    allowed = {-(3 * s + 6) - 2 * study.COST_PER_SIDE for s in range(96, 105) if s != 100}
    assert {round(m, 6) for m in means} <= {round(a, 6) for a in allowed}


def test_mid_sizes_use_only_what_was_announced_and_only_past_clusters(monkeypatch):
    days = pd.bdate_range("2015-01-05", periods=400)
    rows = []
    firsts = []
    for m in range(8):                           # eight monthly mid clusters, 3 auctions each
        first = days[20 + 20 * m]
        firsts.append(first)
        for d, term, size, lag in ((0, "3-Year", 24, 6), (1, "10-Year", 20, 6), (2, "30-Year", 16, 1)):
            rows.append((days[20 + 20 * m + d], term, "mid", size * 1e9, days[20 + 20 * m + d] - pd.Timedelta(days=lag)))
    a = pd.DataFrame(rows, columns=["auction_date", "term", "cluster", "offering_amt", "announce_date"])
    monkeypatch.setattr(study, "load", lambda: a)
    # cluster 7 is bigger: its 3-year is announced on time but is $10bn larger
    a.loc[(a.auction_date == days[20 + 20 * 7]), "offering_amt"] = 34e9
    t = pd.DataFrame({"cluster": "mid", "first_auction": firsts,
                      "last_auction": [f + 2 * pd.offsets.BDay(1) for f in firsts],
                      "auc_i": [20 + 20 * m for m in range(8)], "last_i": [22 + 20 * m for m in range(8)],
                      "ann_i": 0})
    sz = study.mid_sizes(study.Events(t), days)
    assert sz.known_bn.iloc[0] == 44            # 30-year announced one day ahead: after entry (k = 2)
    assert sz.total_bn.iloc[0] == 60
    assert sz.baseline_bn.iloc[:6].isna().all() and not np.isnan(sz.baseline_bn.iloc[6])
    assert sz.baseline_bn.iloc[6] == pytest.approx(44.0)           # past clusters only
    assert sz.ratio.iloc[7] == pytest.approx(54 / 44)               # 34 + 20, vs a 44 baseline
