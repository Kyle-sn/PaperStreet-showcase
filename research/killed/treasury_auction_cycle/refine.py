"""
Stage-3 refinement round for treasury_auction_cycle (ledger row 15, declared before running).

    python -m research.killed.treasury_auction_cycle.refine --ledger-row 15

Mid cluster only, k = 2, anchors public at entry, j in {0, 2, 4}:
  V1  trade only when the par amount announced by the entry day exceeds the mean of the previous
      12 mid clusters (same rule, at least 6 prior): concession scales with supply vs recent issuance;
  V2  trade only in the quarterly refunding months (Feb, May, Aug, Nov).
Controls: the unfiltered mid cluster on the same events, the filtered-out events, and a
month-phase-matched placebo (`local_placebo`). Stop rule (declared in the ledger): drop the
candidate unless the best refined cell has net Sharpe >= 0.30 and a positive Sharpe at 2x cost.
"""

from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from research.killed.stress_residual_reversal.signal_study import deflated_sharpe
from research.killed.treasury_auction_cycle import study as st

N_TRIALS = 33          # ledger: rows 13 (9) + 14 (18) + 15 (6)
STOP_SHARPE = 0.30


def _row(front, ev, j, keep, label, bad, n_total):
    r = st.run_config(front, ev, st.PRIMARY_K, j, pit_only=True, n_draws=0, bad_days=bad,
                      cluster="mid", keep=keep)
    t = st.usable(ev, st.PRIMARY_K, j, len(front), pit_only=True, cluster="mid", keep=keep)
    r["label"], r["n_total"] = label, n_total
    if len(t):
        means, unused = st.local_placebo(front, t, j, n_draws=1000, seed=0)
        r["local_placebo_pctile"] = float((means < r["mean_net_per_event"]).mean())
        r["local_placebo_p95"] = float(np.quantile(means, 0.95))
        r["local_placebo_median"] = float(np.median(means))
        r["placebo_unused"] = unused
    return r


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger-row", type=int, required=True)
    args = ap.parse_args()
    st.require_ledger_row(args.ledger_row, "refine.py")

    front = st.development_front()
    ev = st.build_events(front.index)
    bad = st.degraded_days()
    sizes = st.mid_sizes(ev, front.index)
    mid = ev.table[ev.table.cluster == "mid"]
    month = mid.first_auction.dt.month
    v1_in = sizes.index[sizes.ratio > 1.0]
    v1_out = sizes.index[sizes.ratio <= 1.0]
    v1_base = sizes.index[sizes.ratio.notna()]               # events with a baseline: V1's sample
    v2_in = mid.index[month.isin(st.REFUNDING_MONTHS)]
    v2_out = mid.index[~month.isin(st.REFUNDING_MONTHS)]
    pd.set_option("display.width", 240)
    print(f"mid anchors {len(mid)}; with a size baseline {len(v1_base)}; V1 in {len(v1_in)} / out "
          f"{len(v1_out)}; refunding months {len(v2_in)} / other {len(v2_out)}\n")

    cells = []
    for j in st.JS:
        cells += [
            _row(front, ev, j, v1_in, "V1 size>trend", bad, len(v1_base)),
            _row(front, ev, j, v1_out, "  V1 filtered out", bad, len(v1_base)),
            _row(front, ev, j, v1_base, "  mid, V1 sample", bad, len(v1_base)),
            _row(front, ev, j, v2_in, "V2 refunding", bad, len(mid)),
            _row(front, ev, j, v2_out, "  V2 filtered out", bad, len(mid)),
        ]
    res = pd.DataFrame([{c: v for c, v in r.items() if c != "_sim"} for r in cells])
    trial = res[res.label.isin(["V1 size>trend", "V2 refunding"])]
    sr_std = float((trial.net_sharpe / np.sqrt(st.DAYS)).std())
    dsr = []
    for r in cells:
        if r["label"] in ("V1 size>trend", "V2 refunding") and r["events"]:
            sim = r["_sim"]
            dsr.append(deflated_sharpe(float(r["net_sharpe"] / np.sqrt(st.DAYS)), len(sim),
                                       float(sim.net.skew()), float(sim.net.kurt()) + 3, N_TRIALS, sr_std))
        else:
            dsr.append(np.nan)
    res["deflated_sharpe_N33"] = dsr
    cols = ["label", "j", "events", "net_sharpe", "sharpe_2x_cost", "deflated_sharpe_N33", "ann_return_pct",
            "max_dd_pct", "win_rate", "mean_net_per_event", "mean_gross_ticks", "years_positive",
            "local_placebo_median", "local_placebo_p95", "local_placebo_pctile", "events_degraded"]
    print(res[cols].round(3).to_string(index=False))

    best = trial.sort_values("net_sharpe", ascending=False).iloc[0]
    ok = best.net_sharpe >= STOP_SHARPE and best.sharpe_2x_cost > 0
    print(f"\nStop rule: best refined cell is {best.label} j={int(best.j)} with net Sharpe "
          f"{best.net_sharpe:.3f} and 2x-cost Sharpe {best.sharpe_2x_cost:.3f}: "
          f"{'CONTINUE' if ok else 'DROP'} (needs >= {STOP_SHARPE} and positive at 2x)")
    print("\nYear by year (net $, 1 ZN):")
    for r in cells:
        if r["label"] in ("V1 size>trend", "V2 refunding") and r["events"]:
            y = r["_sim"].net.groupby(r["_sim"].index.year).sum()
            print(f"  {r['label']} j={r['j']}: " + " ".join(f"{yr}:{v:,.0f}" for yr, v in y.items()))


if __name__ == "__main__":
    main()
