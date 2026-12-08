"""
Equity exposure of vix_roll_carry on development data (workflow 3.5, ledger row 9).

    python -m research.killed.vix_roll_carry.equity_exposure

Daily strategy P&L (row-5 runs, settle fills, 3.4 contract count at $75k, as a return on equity)
against SPY close-to-close returns from the local IBKR cache
(data/cached_equity_data/ibkr_daily/bars/SPY.parquet, TRADES, not dividend-adjusted, so ex-dates
carry a small spurious drop). The SPY close (4:00 p.m. ET) and the VX settle (3:00 p.m. Chicago)
are simultaneous. Reported for all days and for days in position, and conditionally on SPY down
days, SPY's worst 5% of days, and VIX close >= 25. Beta is in SPY units: a beta of b means the
day's P&L moved like b x equity of SPY.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from research.killed.vix_roll_carry import study as st
from research.killed.vix_roll_carry.curve import load_curve

SPY = Path(__file__).resolve().parents[2] / "data/cached_equity_data/ibkr_daily/bars/SPY.parquet"
EQUITY = st.EQUITIES[0]
VIX_HIGH = 25.0


def stats(y: pd.Series, x: pd.Series) -> dict:
    if len(y) < 10 or x.std() == 0:
        return {"n": len(y), "corr": np.nan, "beta": np.nan, "mean_strat_bp": np.nan}
    return {"n": len(y), "corr": float(np.corrcoef(y, x)[0, 1]),
            "beta": float(np.cov(y, x)[0, 1] / x.var()),
            "mean_strat_bp": 1e4 * float(y.mean())}


def main() -> None:
    curve, vix, calendar = load_curve()
    spy = pd.read_parquet(SPY).set_index("datetime")["close"]
    spy.index = pd.to_datetime(spy.index)
    spy_ret = spy.pct_change()

    rows = []
    for nmin in st.NMINS:
        held = st.held_series(curve, vix, calendar, nmin)
        one, _ = st.adverse_moves(curve, held)
        n = max(st.contracts_for(EQUITY, st.SHOCK_MULT * one), 1)
        for theta in (None, *st.THETAS):
            run = st.backtest(curve, held, st.states(held, theta), "settle")
            r = run.pnl * n / EQUITY
            df = pd.DataFrame({"r": r, "spy": spy_ret.reindex(r.index),
                               "vix": vix.reindex(r.index),
                               # P&L on date t comes from the position held overnight into t
                               "in_pos": run.position.shift(1).fillna(0).ne(0)}).dropna()
            worst5 = df["spy"] <= df["spy"].quantile(0.05)
            subsets = {"all days": df.index == df.index, "in position": df["in_pos"],
                       "SPY down days": df["spy"] < 0, "SPY worst 5%": worst5,
                       f"VIX >= {VIX_HIGH:g}": df["vix"] >= VIX_HIGH}
            for name, m in subsets.items():
                row = {"N_min": nmin, "theta": "uncond" if theta is None else theta, "subset": name}
                row.update(stats(df.loc[m, "r"], df.loc[m, "spy"]))
                rows.append(row)
    out = pd.DataFrame(rows)
    pd.set_option("display.width", 160)
    print(out.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
