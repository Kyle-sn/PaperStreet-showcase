"""
Stage-3 first pass for vix_roll_carry on development data (workflow 3.1-3.7, ledger rows 4-5).

    python -m research.killed.vix_roll_carry.study

Mechanics (pre-committed in the workflow doc):
- held contract on date t: the nearest monthly with at least N_min trade dates to expiry (3.2);
- roll_t = (F_held,t - VIX_t) / bdays_to_expiry_t (3.1);
- enter short when roll_t >= theta; exit to flat when roll_t < theta / 2 or F_held,t < VIX_t (3.3);
  no decision (state kept) on a date with no same-day VIX close;
- signal on t's settle, trade at t+1: "settle" fills at the t+1 settle (primary); "open" at the
  t+1 open (the 3.3 robustness axis); "worst" at the worse of the two for that side on every
  fill, an upper bound on fill pessimism (D7 reserves worst-of for stress-episode exits; ledger
  row 6). A missing open falls back to the settle. Positions mark at settles;
- a change of held contract while short is a roll: buy the old, sell the new, both at t+1;
- costs per contract side: $10 spread and slippage (0.10 VIX points) + $1.25 fees (3.6).
  Break-even cost per side is reported;
- everything runs at 1 VXM ($100 per VIX point) and is scaled to the 3.4 contract count at the
  target equity afterwards, since P&L and costs are linear in contracts.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from research.killed.stress_residual_reversal.signal_study import deflated_sharpe
from research.killed.vix_roll_carry.curve import DEV_END, DEV_START, bdays_to_expiry, load_curve

MULT = 100.0                 # VXM: $100 per VIX point
SPREAD_PER_SIDE = 10.0      # $ per VXM side (0.10 VIX points; VXM tick is 0.01 at IBKR)
FEES_PER_SIDE = 1.25
COST_PER_SIDE = SPREAD_PER_SIDE + FEES_PER_SIDE
STRESS_BUDGET = 0.15         # of equity (3.4)
SHOCK_MULT = 1.5             # D5, committed before measuring
EQUITIES = (75_000, 50_000)
THETAS = (0.05, 0.10, 0.15)
NMINS = (5, 10)
DAYS = 252

EPISODES = {
    "2008-09 crisis": ("2008-09-01", "2008-12-31"),
    "2010-05 flash crash": ("2010-04-15", "2010-07-15"),
    "2011-08 downgrade": ("2011-07-15", "2011-10-31"),
    "2015-08 devaluation": ("2015-08-01", "2015-09-30"),
    "2018-02 volmageddon": ("2018-01-25", "2018-03-31"),
    "2020-03 covid": ("2020-02-15", "2020-04-30"),
}


def held_series(curve: pd.DataFrame, vix: pd.Series, calendar, nmin: int) -> pd.DataFrame:
    """Per date: held contract, its expiry, settle, bdays to expiry, VIX close, roll."""
    c = curve.copy()
    c["bdays"] = bdays_to_expiry(c["date"], c["expiry"], calendar)
    c = c[c["bdays"] >= nmin]
    held = c.sort_values(["date", "expiry"]).groupby("date").first()
    held["vix"] = vix.reindex(held.index)
    held["roll"] = (held["settle"] - held["vix"]) / held["bdays"]
    return held


def states(held: pd.DataFrame, theta: float | None) -> pd.Series:
    """Desired state after each date's decision: True = short. theta None = always short."""
    if theta is None:
        return pd.Series(True, index=held.index)
    out, short = [], False
    for roll, f, v in zip(held["roll"], held["settle"], held["vix"]):
        if not np.isnan(roll):
            if short and (roll < theta / 2 or f < v):
                short = False
            elif not short and roll >= theta:
                short = True
        out.append(short)
    return pd.Series(out, index=held.index)


@dataclass
class Run:
    pnl: pd.Series           # daily net P&L, 1 contract, $
    gross: pd.Series         # daily P&L before costs (fill slippage of the "worst" axis included)
    sides: int               # contract sides traded
    entries: int
    rolls: int
    in_market: float         # share of days short
    position: pd.Series      # signed contracts held overnight after each date's trades (1-contract run)


def backtest(curve: pd.DataFrame, held: pd.DataFrame, short: pd.Series, fill: str) -> Run:
    px = curve.set_index(["date", "contract"])
    settle, opn = px["settle"], px["open"]
    dates = held.index
    gross = pd.Series(0.0, index=dates)
    cost = pd.Series(0.0, index=dates)
    position = pd.Series(0, index=dates)
    pos_contract, pos = None, 0      # holding during (t, t+1]
    sides = entries = rolls = 0
    days_short = 0

    for i in range(len(dates) - 1):
        t, t1 = dates[i], dates[i + 1]
        if pos:
            gross[t1] += pos * (settle[(t1, pos_contract)] - settle[(t, pos_contract)]) * MULT
            days_short += 1

        target_contract = held["contract"].iat[i]
        target = -1 if short.iat[i] else 0
        trades = []
        if pos and (not target or target_contract != pos_contract):
            trades.append((pos_contract, -pos))
        if target and (not pos or target_contract != pos_contract):
            trades.append((target_contract, target))
            if pos:
                rolls += 1
            else:
                entries += 1
        for c, q in trades:
            s1 = settle[(t1, c)]
            if fill != "settle":
                o1 = opn.get((t1, c), np.nan)
                o1 = s1 if np.isnan(o1) else o1
                if fill == "open":
                    price = o1
                else:
                    price = max(s1, o1) if q > 0 else min(s1, o1)
                gross[t1] -= q * (price - s1) * MULT
            cost[t1] += abs(q) * COST_PER_SIDE
            sides += abs(q)
        pos_contract, pos = (target_contract, target) if target else (None, 0)
        position[t1] = pos

    return Run(pnl=gross - cost, gross=gross, sides=sides, entries=entries, rolls=rolls,
               in_market=days_short / max(len(dates) - 1, 1), position=position)


def adverse_moves(curve: pd.DataFrame, held: pd.DataFrame) -> tuple[float, float]:
    """Largest 1-day and 5-day rise (VIX points) of the held contract, same contract throughout."""
    px = curve.set_index(["date", "contract"])["settle"]
    d = held.index
    one, five = [], []
    for i in range(len(d) - 1):
        c = held["contract"].iat[i]
        if (d[i + 1], c) in px.index:
            one.append(px[(d[i + 1], c)] - px[(d[i], c)])
        if i + 5 < len(d) and (d[i + 5], c) in px.index:
            five.append(px[(d[i + 5], c)] - px[(d[i], c)])
    return max(one), max(five)


def contracts_for(equity: float, shock_pts: float) -> int:
    return int(STRESS_BUDGET * equity // (shock_pts * MULT))


def summarize(run: Run, n: int, equity: float) -> dict:
    pnl = run.pnl * n
    r = pnl / equity
    eq = equity + pnl.cumsum()
    dd = (eq - eq.cummax()).min()
    years = pnl.groupby(pnl.index.year).sum()
    pos_years = years[years > 0]
    top2 = years.sort_values(ascending=False).head(2).sum() / years.sum() if years.sum() > 0 else np.nan
    n_years = len(pnl) / DAYS
    return {
        "contracts": n,
        "net_sharpe": r.mean() / r.std() * np.sqrt(DAYS) if r.std() > 0 else np.nan,
        "ann_return_pct": 100 * pnl.sum() / equity / n_years,
        "max_dd_pct": 100 * dd / equity,
        "worst_day_pct": 100 * r.min(),
        "skew": float(r.skew()),
        "q01_pct": 100 * r.quantile(0.01),
        "q05_pct": 100 * r.quantile(0.05),
        "years_positive": f"{len(pos_years)}/{len(years)}",
        "top2_years_share": top2,
        "entries_per_yr": run.entries / n_years,
        "rolls_per_yr": run.rolls / n_years,
        "in_market": run.in_market,
        "breakeven_per_side": run.gross.sum() / run.sides if run.sides else np.nan,
    }


def episode_table(run: Run, n: int, equity: float) -> pd.DataFrame:
    rows = []
    for name, (a, b) in EPISODES.items():
        p = run.pnl[a:b] * n
        eq = p.cumsum()
        trough = (eq - eq.cummax().clip(lower=0)).min() if len(eq) else 0.0
        rows.append({"episode": name, "pnl_pct": 100 * p.sum() / equity,
                     "worst_drawdown_pct": 100 * trough / equity})
    return pd.DataFrame(rows).set_index("episode")


def main() -> None:
    curve, vix, calendar = load_curve()
    assert curve["date"].max() <= DEV_END and curve["date"].min() >= DEV_START
    pd.set_option("display.width", 200)

    helds, shocks = {}, {}
    print(f"Development {DEV_START:%Y-%m-%d} to {DEV_END:%Y-%m-%d}; cost ${COST_PER_SIDE:.2f}/side/VXM\n")
    for nmin in NMINS:
        helds[nmin] = held_series(curve, vix, calendar, nmin)
        one, five = adverse_moves(curve, helds[nmin])
        shocks[nmin] = SHOCK_MULT * one
        ns = {e: contracts_for(e, shocks[nmin]) for e in EQUITIES}
        print(f"N_min={nmin}: largest 1-day rise {one:.2f} pts, 5-day {five:.2f} pts; "
              f"shock {shocks[nmin]:.2f} pts -> contracts {ns}")
    print()

    results, runs = [], {}
    for nmin in NMINS:
        held = helds[nmin]
        for theta in (None, *THETAS):
            st = states(held, theta)
            for fill in ("settle", "open", "worst"):
                run = backtest(curve, held, st, fill)
                runs[(nmin, theta, fill)] = run
                n = max(contracts_for(EQUITIES[0], shocks[nmin]), 1)
                row = {"N_min": nmin, "theta": "uncond" if theta is None else theta, "fill": fill}
                row.update(summarize(run, n, EQUITIES[0]))
                results.append(row)
    res = pd.DataFrame(results)

    # Deflated Sharpe over the 8 counted trials (settle fills), per-period Sharpes.
    trials = res[res.fill == "settle"]
    per_period = trials["net_sharpe"] / np.sqrt(DAYS)
    sr_std = float(per_period.std())
    dsr = []
    for _, row in res.iterrows():
        run = runs[(row.N_min, None if row.theta == "uncond" else row.theta, row.fill)]
        r = run.pnl
        dsr.append(deflated_sharpe(row.net_sharpe / np.sqrt(DAYS), len(r), float(r.skew()),
                                   float(r.kurt()) + 3, len(trials), sr_std))
    res["deflated_sharpe"] = dsr

    cols = ["N_min", "theta", "fill", "contracts", "net_sharpe", "deflated_sharpe", "ann_return_pct",
            "max_dd_pct", "worst_day_pct", "skew", "q01_pct", "years_positive", "top2_years_share",
            "entries_per_yr", "rolls_per_yr", "in_market", "breakeven_per_side"]
    print(f"At ${EQUITIES[0]:,} (contract count from 3.4):")
    print(res[cols].round(3).to_string(index=False))

    print("\nPer-episode, settle fills | worst-of fills (% of equity, at the 3.4 contract count):")
    for nmin in NMINS:
        n = max(contracts_for(EQUITIES[0], shocks[nmin]), 1)
        for theta in (None, *THETAS):
            a = episode_table(runs[(nmin, theta, "settle")], n, EQUITIES[0])
            b = episode_table(runs[(nmin, theta, "worst")], n, EQUITIES[0])  # D7 stress-loss fills
            label = "uncond" if theta is None else theta
            print(f"\nN_min={nmin} theta={label}")
            print(a.join(b, lsuffix="_settle", rsuffix="_worst").round(2).to_string())

    out = res[cols]
    out.to_csv(f"{__file__.rsplit('/', 1)[0]}/first_pass_results.csv", index=False)


if __name__ == "__main__":
    main()
