"""
Stage-3 walk-forward (3.7) and margin stress (3.4) for vix_roll_carry, development data only
(ledger rows 7-8). Reuses the row-5 runs from study.py; no new variants.

    python -m research.killed.vix_roll_carry.robustness

Walk-forward: expanding window over the 6 conditional cells (settle fills). For each year Y in
2011-2020, pick the cell with the best net Sharpe on 2007-04-02 .. Y-1 year-end and take that
cell's continuous run for year Y. Switching cells at a year-end is not traded explicitly; the
stitched series is each chosen cell's own path, so a year that starts mid-position inherits it.

Margin stress: VXM initial margin = 1/10 of CFE VX initial margin (vx_margin_history.csv,
transcribed from Cboe's since-inception PDF in data/raw/cboe/margins/). The schedule ends at
2015-01-13; from then on the requirement is set to 3x the record VX margin ($10,625, 2008-10-24)
because the actual 2015-2020 schedule is not transcribed. Margin is charged on the position held
overnight against equity at that day's settle. Reports the minimum excess equity, and the
headroom multiple: equity at the tightest in-position day divided by the record VXM margin times
the contracts held, i.e. how many times the 2008 record margin the account could have carried.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from research.killed.vix_roll_carry import study as st
from research.killed.vix_roll_carry.curve import load_curve

HERE = Path(__file__).parent
EQUITY = st.EQUITIES[0]
RECORD_VX_MARGIN = 10_625.0
SCHEDULE_END = pd.Timestamp("2015-01-13")
STRESS_MULT = 3.0
FIRST_OOS_YEAR, LAST_OOS_YEAR = 2011, 2020


def sharpe(pnl: pd.Series) -> float:
    return float(pnl.mean() / pnl.std() * np.sqrt(st.DAYS)) if pnl.std() > 0 else np.nan


def margin_per_vxm(dates: pd.DatetimeIndex) -> pd.Series:
    sched = pd.read_csv(HERE / "vx_margin_history.csv", parse_dates=["date"]).set_index("date")["initial"]
    vx = sched.reindex(sched.index.union(dates)).ffill().reindex(dates)
    vx[dates >= SCHEDULE_END] = STRESS_MULT * RECORD_VX_MARGIN
    return vx / 10.0


def main() -> None:
    curve, vix, calendar = load_curve()
    runs, sizes = {}, {}
    for nmin in st.NMINS:
        held = st.held_series(curve, vix, calendar, nmin)
        one, _ = st.adverse_moves(curve, held)
        sizes[nmin] = max(st.contracts_for(EQUITY, st.SHOCK_MULT * one), 1)
        for theta in (None, *st.THETAS):
            runs[(nmin, theta)] = st.backtest(curve, held, st.states(held, theta), "settle")

    cells = [(n, t) for n in st.NMINS for t in st.THETAS]
    pnl = {k: r.pnl * sizes[k[0]] for k, r in runs.items()}

    # --- walk-forward ---------------------------------------------------------------------
    picks, oos = [], []
    for year in range(FIRST_OOS_YEAR, LAST_OOS_YEAR + 1):
        train_end = pd.Timestamp(f"{year - 1}-12-31")
        scores = {c: sharpe(pnl[c][:train_end]) for c in cells}
        best = max(scores, key=scores.get)
        picks.append({"year": year, "N_min": best[0], "theta": best[1],
                      "train_sharpe": round(scores[best], 2)})
        oos.append(pnl[best][str(year)])
    wf = pd.concat(oos)
    window = slice(f"{FIRST_OOS_YEAR}-01-01", f"{LAST_OOS_YEAR}-12-31")
    hindsight = max(cells, key=lambda c: sharpe(pnl[c]))
    eq_weight = sum(pnl[c] for c in cells) / len(cells)

    print("Walk-forward picks (selection on data up to the prior year-end):")
    print(pd.DataFrame(picks).to_string(index=False))
    comp = {
        "walk-forward": wf,
        f"hindsight best {hindsight}": pnl[hindsight][window],
        "equal-weight 6 cells": eq_weight[window],
        "unconditional N_min=10": pnl[(10, None)][window],
    }
    print(f"\n{FIRST_OOS_YEAR}-{LAST_OOS_YEAR}, $ at {EQUITY:,}:")
    rows = []
    for name, p in comp.items():
        eq = p.cumsum()
        rows.append({"series": name, "net_sharpe": sharpe(p),
                     "ann_return_pct": 100 * p.sum() / EQUITY / (len(p) / st.DAYS),
                     "max_dd_pct": 100 * (eq - eq.cummax().clip(lower=0)).min() / EQUITY,
                     "years_positive": f"{int((p.groupby(p.index.year).sum() > 0).sum())}/{p.index.year.nunique()}"})
    print(pd.DataFrame(rows).round(2).to_string(index=False))

    # --- margin stress --------------------------------------------------------------------
    print(f"\nMargin stress at {EQUITY:,}: VXM margin = VX/10, actual schedule to "
          f"{SCHEDULE_END:%Y-%m-%d}, then {STRESS_MULT:g}x the record")
    rows = []
    for (nmin, theta), run in runs.items():
        n = sizes[nmin]
        equity = EQUITY + pnl[(nmin, theta)].cumsum()
        held_n = run.position.abs() * n
        req = held_n * margin_per_vxm(equity.index)
        excess = equity - req
        on = held_n > 0
        headroom = (equity[on] / (held_n[on] * RECORD_VX_MARGIN / 10)).min() if on.any() else np.nan
        worst = excess[on].idxmin() if on.any() else None
        rows.append({"N_min": nmin, "theta": "uncond" if theta is None else theta, "contracts": n,
                     "peak_margin_$": req.max(), "min_excess_$": excess[on].min() if on.any() else np.nan,
                     "on": f"{worst:%Y-%m-%d}" if worst is not None else "-",
                     "headroom_x_record": headroom})
    print(pd.DataFrame(rows).round(1).to_string(index=False))


if __name__ == "__main__":
    main()
