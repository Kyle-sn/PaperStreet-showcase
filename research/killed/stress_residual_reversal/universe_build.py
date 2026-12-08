"""
Load the IBKR daily panels and build the point-in-time universe (workflow 2.1 rules 3 to 8).

    python -m research.killed.stress_residual_reversal.universe_build build
    python -m research.killed.stress_residual_reversal.universe_build mechanics

build      Full rules (504-day history) over everything the pull supports. Writes
           ibkr_daily/universe_eligible.parquet and universe_diag.csv. Uses no returns beyond
           the trailing beta that rule 7 defines.
mechanics  MECHANICS TEST ONLY, not a rule change. Runs the same code on the 2024-07..2026-07
           cache overlap with the history requirement shortened to 252 days (the cache cannot
           supply 504), once on IBKR data and once on the cache's own close / dollar volume for
           the same pool, and reports how much the two memberships agree. Quantifies the rule 5
           noise from IBKR undercounting consolidated volume.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from research.killed.stress_residual_reversal.universe import build_universe

ROOT = Path(__file__).resolve().parents[2] / "data" / "cached_equity_data"
OUT = ROOT / "ibkr_daily"
BARS = OUT / "bars"


def _split_factor(sym: str, cal: pd.DatetimeIndex) -> pd.Series:
    f = pd.Series(1.0, index=cal)
    p = ROOT / "corp_actions" / f"{sym}.splits.parquet"
    if p.exists():
        for r in pd.read_parquet(p).itertuples():
            f[cal < pd.Timestamp(r.execution_date)] *= r.split_to / r.split_from
    return f


def load_ibkr_panels(names: list[str] | None = None):
    """(close, dollar_volume, raw_px, mkt_close) on the SPY calendar. IBKR daily volume is already
    split-adjusted (cache dollar volume / IBKR close x volume has no step at splits), so dollar
    volume is IBKR close x volume; only the price floor needs an un-split price."""
    spy = pd.read_parquet(BARS / "SPY.parquet").set_index("datetime").close
    cal = spy.index
    t = pd.read_csv(OUT / "types.csv")
    pool = t[t.stockType == "COMMON"].head(1000).symbol.tolist()
    if names is not None:
        pool = [s for s in pool if s in names]
    close, vol, fac = {}, {}, {}
    for s in pool:
        f = BARS / f"{s}.parquet"
        if not f.exists():
            continue
        d = pd.read_parquet(f)
        if d.empty:
            continue
        d = d.set_index("datetime").reindex(cal)
        ok = d.volume.fillna(0) > 0  # holiday placeholders and no-trade bars
        close[s] = d.close.where(ok)
        vol[s] = d.volume.where(ok)
        fac[s] = _split_factor(s, cal)
    close, vol = pd.DataFrame(close), pd.DataFrame(vol)
    raw_px = close * pd.DataFrame(fac)
    return close, close * vol, raw_px, spy


def cmd_build():
    close, dv, raw, spy = load_ibkr_panels()
    print(f"{close.shape[1]} names, {len(close)} days {close.index[0].date()}..{close.index[-1].date()}")
    elig, diag = build_universe(close, dv, raw, spy)
    elig.to_parquet(OUT / "universe_eligible.parquet")
    diag.to_csv(OUT / "universe_diag.csv")
    print(diag.describe().loc[["min", "50%", "max"]].round(0).to_string())
    print("months blocked by rule 8:", int(diag.no_entries.sum()), "of", len(diag))


def cmd_mechanics():
    close, dv, raw, spy = load_ibkr_panels()
    names = list(close.columns)
    c = pd.read_parquet(ROOT / "daily_closes" / "bars.parquet")
    c["date"] = pd.to_datetime(c.date)
    c = c[(c.dollar_volume > 0) & (c.raw_close > 0)]
    cache = {k: c.pivot(index="date", columns="symbol", values=k) for k in
             ("close_split", "raw_close", "dollar_volume")}
    lo, hi = cache["close_split"].index[0], cache["close_split"].index[-1]
    win = close.index[(close.index >= lo) & (close.index <= hi)]
    ib = build_universe(close.loc[win], dv.loc[win], raw.loc[win], spy.loc[win], history=252)
    cn = [s for s in names if s in cache["close_split"].columns]
    ca = build_universe(cache["close_split"].reindex(win)[cn], cache["dollar_volume"].reindex(win)[cn],
                        cache["raw_close"].reindex(win)[cn], spy.loc[win], history=252)
    rows = []
    for d in ib[0].index.intersection(ca[0].index):
        a, b = set(ib[0].columns[ib[0].loc[d]]), set(ca[0].columns[ca[0].loc[d]])
        rows.append(dict(date=d.date(), ib_n=len(a), cache_n=len(b), overlap=len(a & b),
                         jaccard=round(len(a & b) / max(len(a | b), 1), 3),
                         ib_r5=int(ib[1].loc[d, "r5"]), cache_r5=int(ca[1].loc[d, "r5"])))
    print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    {"build": cmd_build, "mechanics": cmd_mechanics}[sys.argv[1]]()
