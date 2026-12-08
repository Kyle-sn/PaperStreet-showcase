"""
Candidate list, `stockType` resolution and daily-bar pull for the stress_residual_reversal
universe (workflow section 2.1). No returns are computed here.

    python -m research.killed.stress_residual_reversal.ibkr_daily_pull candidates
    python -m research.killed.stress_residual_reversal.ibkr_daily_pull types
    python -m research.killed.stress_residual_reversal.ibkr_daily_pull bars [--limit N]

candidates  Cache symbols ranked by their peak 252-day median dollar volume anywhere in the
            cache window (no IBKR). The pull-cost floor of workflow 2.1 rule 1.
types       Resolve candidates in rank order via reqContractDetails and keep stockType COMMON
            until N_COMMON are found. Writes conId, which keys the bar pull.
bars        Longest-available TRADES daily history per kept name, plus SPY and VIX. Resumable:
            names with a cached file are skipped. Raw IBKR volume is stored untouched; the
            unit and split treatment are established against the cache in the mechanics check.

Output: data/cached_equity_data/ibkr_daily/ (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd
from ibapi.contract import Contract

from research.session import Session
from research.killed.stress_residual_reversal.ibkr_depth_probe import Pacer, _fetch
from research.killed.stress_residual_reversal.ibkr_reference_probe import _Details

ROOT = Path(__file__).resolve().parents[2] / "data" / "cached_equity_data"
CACHE = ROOT / "daily_closes"
OUT = ROOT / "ibkr_daily"
BARS = OUT / "bars"

N_COMMON = 1000        # pre-declared candidate floor (workflow 2.1 rule 1)
N_SCAN = 3000          # how far down the rank to look for COMMON names
WINDOW = 252
MIN_OBS = 200
MAX_PENDING = 3        # consecutive unconfirmed misses before the bar pull assumes an outage


def _ib_symbol(sym: str) -> str:
    return sym.replace(".", " ")  # BRK.B is stored as "BRK B" at IBKR


def cmd_candidates():
    OUT.mkdir(parents=True, exist_ok=True)
    b = pd.read_parquet(CACHE / "bars.parquet", columns=["symbol", "date", "raw_close", "dollar_volume"])
    b = b[(b.raw_close > 0) & (b.dollar_volume > 0)]
    dv = b.pivot(index="date", columns="symbol", values="dollar_volume").sort_index()
    peak = dv.rolling(WINDOW, min_periods=MIN_OBS).median().max().dropna().sort_values(ascending=False)
    top = peak.head(N_SCAN)
    top.rename("peak_median_dv").to_frame().to_csv(OUT / "candidates.csv")
    print(f"{len(peak)} symbols with >= {MIN_OBS} valid days; wrote top {len(top)} "
          f"(rank {N_SCAN} peak median dv ${top.iloc[-1]/1e6:.1f}M)")


def cmd_types(session: Session):
    cand = pd.read_csv(OUT / "candidates.csv").symbol.tolist()
    path = OUT / "types.csv"
    done = pd.read_csv(path) if path.exists() else pd.DataFrame(
        columns=["symbol", "stockType", "conId", "primaryExch", "longName", "n_matches"])
    seen = set(done.symbol)
    rows = done.to_dict("records")
    det = _Details(session._app)
    n_common = sum(r["stockType"] == "COMMON" for r in rows)
    for i, s in enumerate(cand):
        if n_common >= N_COMMON:
            break
        if s in seen:
            continue
        res = det.lookup(20000 + i, _ib_symbol(s))
        if res:
            cd = res[0]
            rows.append(dict(symbol=s, stockType=cd.stockType, conId=cd.contract.conId,
                             primaryExch=cd.contract.primaryExchange, longName=cd.longName,
                             n_matches=len(res)))
        else:
            rows.append(dict(symbol=s, stockType=None, conId=None, primaryExch=None,
                             longName=None, n_matches=0))
        n_common += rows[-1]["stockType"] == "COMMON"
        if len(rows) % 100 == 0:
            pd.DataFrame(rows).to_csv(path, index=False)
            print(f"{len(rows)} resolved, {n_common} COMMON", flush=True)
        time.sleep(0.02)
    df = pd.DataFrame(rows)
    df.to_csv(path, index=False)
    print(df.stockType.fillna("unresolved").value_counts().to_string())
    print(f"COMMON kept: {n_common}; scanned to candidate rank {len(df)}")


def _bar_contract(conId: int | None, symbol: str, kind: str) -> Contract:
    c = Contract()
    if kind == "VIX":
        c.symbol, c.secType, c.exchange, c.currency = "VIX", "IND", "CBOE", "USD"
    elif conId:
        c.conId, c.exchange = int(conId), "SMART"
    else:
        c.symbol, c.secType, c.exchange, c.currency = symbol, "STK", "SMART", "USD"
    return c


def cmd_bars(session: Session, limit: int | None):
    BARS.mkdir(parents=True, exist_ok=True)
    t = pd.read_csv(OUT / "types.csv")
    t = t[t.stockType == "COMMON"].head(N_COMMON)
    jobs = [("SPY", None, "STK"), ("VIX", None, "VIX")] + [
        (r.symbol, r.conId, "STK") for r in t.itertuples()]
    pacer = Pacer()
    app = session._app
    fetched = missed = 0
    # _fetch cannot tell a rejected request from a timeout or dropped connection, so a miss is
    # only recorded as "no data" once a later fetch succeeds (the connection was healthy).
    pending: list[Path] = []
    for sym, conId, kind in jobs:
        f = BARS / f"{sym.replace('/', '_')}.parquet"
        if f.exists():
            continue
        if limit is not None and fetched + missed >= limit:
            break
        pacer.wait()
        df = _fetch(app, _bar_contract(conId, _ib_symbol(sym), kind), "35 Y", "TRADES", timeout=60)
        if df is None or df.empty:
            pending.append(f)
            print(f"{sym}: no data (unconfirmed)", flush=True)
            if len(pending) >= MAX_PENDING:
                print(f"{len(pending)} consecutive misses; assuming an outage, stopping. "
                      "No markers written; rerun to resume.", flush=True)
                return 1
            continue
        for m in pending:
            pd.DataFrame().to_parquet(m)  # empty marker so a resumed run does not retry forever
            missed += 1
        pending.clear()
        df["volume"] = df["volume"].astype(float)
        df.reset_index().to_parquet(f)
        fetched += 1
        if fetched % 25 == 0:
            print(f"{fetched} fetched, {missed} empty (last {sym} from {df.index[0].date()})", flush=True)
    if pending:
        print(f"{len(pending)} trailing misses left unmarked (retried on next run)")
    print(f"done: {fetched} fetched, {missed} empty this run")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["candidates", "types", "bars"])
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    if a.cmd == "candidates":
        return cmd_candidates()
    with Session() as session:
        return cmd_types(session) if a.cmd == "types" else cmd_bars(session, a.limit)


if __name__ == "__main__":
    sys.exit(main())
