"""
Stage-5 holdout for vix_roll_carry: the frozen configuration (workflow section 4), run once on
2021-01-01 to the latest data, no changes (ledger row 10).

    python -m research.killed.vix_roll_carry.holdout --dev-only   # development trade profile (freeze record)
    python -m research.killed.vix_roll_carry.holdout              # the one holdout run

Frozen: N_min 10, theta_in 0.15, exit at theta_in / 2 or backwardation, short only, settle fills
(next-open and worst-of reported alongside), $10 + $1.25 per side per VXM, sizing shock fixed at
the development value (22.875 VIX points, not re-measured), 4 VXM at $75k / 3 at $50k. The
holdout starts flat on 2021-01-01; the unconditional short at N_min 10 is the benchmark.
"""

from __future__ import annotations

import sys

import numpy as np
import pandas as pd

from research.killed.vix_roll_carry import study as st
from research.killed.vix_roll_carry.curve import DEV_END, DEV_START, load_curve

NMIN, THETA = 10, 0.15
SHOCK_PTS = 22.875
HOLDOUT_START = pd.Timestamp("2021-01-01")
EPISODES = {
    "2022 bear market": ("2022-01-01", "2022-12-31"),
    "2024-08 yen carry unwind": ("2024-07-15", "2024-09-15"),
    "2025-04 tariff shock": ("2025-03-15", "2025-05-31"),
}


def trade_profile(run: st.Run) -> dict:
    """Trades from entry to exit (rolls stay inside one trade): count, average holding days,
    win rate on net P&L."""
    pos = run.position.ne(0)
    trade_id = (pos & ~pos.shift(1, fill_value=False)).cumsum().where(pos)
    # P&L on day d comes from the position held overnight into d.
    pnl_trade = run.pnl.groupby(trade_id.shift(1)).sum()
    hold = pos.groupby(trade_id).sum()
    return {"trades": int(hold.size), "avg_hold_days": float(hold.mean()) if hold.size else np.nan,
            "win_rate": float((pnl_trade > 0).mean()) if pnl_trade.size else np.nan}


def evaluate(curve, vix, calendar, label: str) -> None:
    held = st.held_series(curve, vix, calendar, NMIN)
    years = len(held) / st.DAYS
    print(f"{label}: {held.index[0]:%Y-%m-%d} to {held.index[-1]:%Y-%m-%d} ({years:.1f} years)")
    rows = []
    for theta, name in ((THETA, "frozen"), (None, "unconditional")):
        for fill in ("settle", "open", "worst"):
            run = st.backtest(curve, held, st.states(held, theta), fill)
            for equity in st.EQUITIES:
                n = st.contracts_for(equity, SHOCK_PTS)
                row = {"series": name, "fill": fill, "equity": equity}
                row.update(st.summarize(run, n, equity))
                row.update(trade_profile(run))
                rows.append(row)
            if fill in ("settle", "worst") and theta == THETA:
                n = st.contracts_for(st.EQUITIES[0], SHOCK_PTS)
                eps = {k: v for k, v in EPISODES.items() if pd.Timestamp(v[0]) >= held.index[0]}
                if eps:
                    saved, st.EPISODES = st.EPISODES, eps
                    print(f"\nEpisodes ({name}, {fill} fills, % of $75k):")
                    print(st.episode_table(run, n, st.EQUITIES[0]).round(2).to_string())
                    st.EPISODES = saved
    cols = ["series", "fill", "equity", "contracts", "net_sharpe", "ann_return_pct", "max_dd_pct",
            "worst_day_pct", "skew", "years_positive", "top2_years_share", "trades", "avg_hold_days",
            "win_rate", "entries_per_yr", "rolls_per_yr", "in_market", "breakeven_per_side"]
    pd.set_option("display.width", 220)
    print()
    print(pd.DataFrame(rows)[cols].round(3).to_string(index=False))


def main() -> None:
    if "--dev-only" in sys.argv:
        evaluate(*load_curve(DEV_START, DEV_END), "Development")
        return
    curve, vix, calendar = load_curve(HOLDOUT_START, pd.Timestamp.today().normalize())
    evaluate(curve, vix, calendar, "Holdout")


if __name__ == "__main__":
    main()
