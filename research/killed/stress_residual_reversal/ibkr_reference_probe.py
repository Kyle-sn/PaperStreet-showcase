"""
IBKR reference probes for stress_residual_reversal (workflow sections 2.1 rule 2 and 2.4).
Read-only; no returns are computed.

    python -m research.killed.stress_residual_reversal.ibkr_reference_probe types
    python -m research.killed.stress_residual_reversal.ibkr_reference_probe reconcile

types      Does reqContractDetails give a usable common-stock whitelist? Looks up every
           name that the cache says passes rules 3, 5 and 6 at the last month-start
           (252-day history; see TRIAL_LEDGER.md) and tabulates `stockType`.
reconcile  Compare IBKR TRADES / ADJUSTED_LAST daily closes against the cache's
           close_split / close_adj over the overlap, for a fixed list of names that
           split or paid dividends in the window.

Contract-details callbacks are attached to the research session's IBApp instance here
rather than in ib_app.py, which stays production-only.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
from ibapi.contract import Contract

from research.session import Session
from research.killed.stress_residual_reversal.ibkr_depth_probe import Pacer, _fetch

CACHE = Path(__file__).resolve().parents[2] / "data" / "cached_equity_data" / "daily_closes"
K = 600
PRICE_FLOOR = 10.0
HISTORY = 252

# Fixed, not screened: names with a split and/or regular dividends in the cache window.
RECONCILE_NAMES = ["AVGO", "ANET", "LRCX", "SMCI", "NFLX", "NOW", "ORLY", "CTAS", "FAST",
                   "KO", "XOM", "JPM", "SPY", "QQQ"]


def cache_pool(reb_index: int = -1, k: int = K) -> tuple[str, list[str]]:
    """Top-k names by 252-day median dollar volume at a month-start (rules 3, 5, 6)."""
    b = pd.read_parquet(CACHE / "bars.parquet")
    b["valid"] = (b.raw_close > 0) & (b.dollar_volume > 0)
    dv = b.pivot(index="date", columns="symbol", values="dollar_volume")
    px = b.pivot(index="date", columns="symbol", values="raw_close")
    valid = b.pivot(index="date", columns="symbol", values="valid").fillna(False).astype(bool)
    dates = list(dv.index)
    firsts = pd.Series(dates).groupby(pd.Series(dates).str[:7]).first().tolist()
    rebs = [d for d in firsts if dates.index(d) >= HISTORY]
    d = rebs[reb_index]
    w = dates[dates.index(d) - HISTORY:dates.index(d)]
    v = valid.loc[w]
    ok = (v.mean() >= 0.95) & (px.loc[w].where(v).median() >= PRICE_FLOOR)
    med = dv.loc[w].where(v).median()[ok].dropna().sort_values(ascending=False)
    return d, list(med.head(k).index)


class _Details:
    """contractDetails collector attached to a live IBApp instance."""

    def __init__(self, app):
        self.app, self.rows, self.done, self.errs = app, {}, {}, {}
        self.lock = threading.Lock()
        app.contractDetails = self._details
        app.contractDetailsEnd = self._end
        orig = app.error

        def error(reqId, *args, **kw):
            orig(reqId, *args, **kw)
            if reqId in self.done:
                self.errs[reqId] = args[1] if len(args) > 1 else None  # args: (time, code, msg, ...)
                self.done[reqId].set()

        app.error = error

    def _details(self, reqId, cd):
        with self.lock:
            self.rows.setdefault(reqId, []).append(cd)

    def _end(self, reqId):
        self.done[reqId].set()

    def lookup(self, req_id: int, symbol: str, timeout: float = 8.0):
        c = Contract()
        c.symbol, c.secType, c.exchange, c.currency = symbol, "STK", "SMART", "USD"
        self.done[req_id] = threading.Event()
        self.app.reqContractDetails(req_id, c)
        self.done[req_id].wait(timeout)
        return self.rows.get(req_id, [])


def cmd_types(session: Session):
    reb, names = cache_pool()
    print(f"pool: {len(names)} names at {reb}")
    det = _Details(session._app)
    out = []
    for i, s in enumerate(names):
        rows = det.lookup(9000 + i, s)
        if not rows:
            out.append((s, None, None, None, 0))
            continue
        cd = rows[0]
        out.append((s, cd.stockType, cd.contract.primaryExchange, cd.longName, len(rows)))
        time.sleep(0.02)
    df = pd.DataFrame(out, columns=["symbol", "stockType", "primaryExch", "longName", "n_matches"])
    print("\nstockType counts (None = unresolved):")
    print(df.stockType.fillna("None").value_counts().to_string())
    print("\nmultiple matches:", int((df.n_matches > 1).sum()))
    for t in df.stockType.dropna().unique():
        if t != "COMMON":
            sub = df[df.stockType == t]
            print(f"\n{t} ({len(sub)}): {', '.join(sub.symbol.head(60))}")
    print("\nunresolved:", ", ".join(df[df.stockType.isna()].symbol))


def _ib_closes(app, pacer, symbol: str, what: str) -> pd.Series | None:
    c = Contract()
    c.symbol, c.secType, c.exchange, c.currency = symbol, "STK", "SMART", "USD"
    pacer.wait()
    df = _fetch(app, c, "3 Y", what)
    return None if df is None else df.close.rename(symbol)


def cmd_reconcile(session: Session):
    b = pd.read_parquet(CACHE / "bars.parquet")
    b = b[(b.raw_close > 0) & b.symbol.isin(RECONCILE_NAMES)]
    pacer = Pacer()
    app = session._app
    print(f"{'name':5} {'what':14} {'n_both':>6} {'med|d|%':>8} {'max|d|%':>8} {'>0.1%':>6} "
          f"{'ratio_spread%':>13}  worst date")
    for s in RECONCILE_NAMES:
        c = b[b.symbol == s].set_index("date")
        for what, col in (("TRADES", "close_split"), ("ADJUSTED_LAST", "close_adj")):
            ib = _ib_closes(app, pacer, s, what)
            if ib is None:
                print(f"{s:5} {what:14} no IBKR data")
                continue
            ib.index = ib.index.strftime("%Y-%m-%d")
            j = pd.concat([ib.rename("ib"), c[col].rename("cache")], axis=1, join="inner")
            rel = (j.ib / j.cache - 1).abs() * 100
            # ADJUSTED_LAST is adjusted through today and the cache through its end date, so the
            # level can differ by a constant dividend factor: judge it by how much the ratio moves.
            ratio = j.ib / j.cache
            spread = (ratio.max() / ratio.min() - 1) * 100
            lvl = rel.median() if what == "TRADES" else (ratio / ratio.median() - 1).abs().median() * 100
            mx = rel.max() if what == "TRADES" else ((ratio / ratio.median() - 1).abs() * 100).max()
            gt = int((rel > 0.1).sum()) if what == "TRADES" else int(((ratio / ratio.median() - 1).abs() * 100 > 0.1).sum())
            worst = (rel if what == "TRADES" else (ratio / ratio.median() - 1).abs()).idxmax()
            print(f"{s:5} {what:14} {len(j):>6} {lvl:>8.3f} {mx:>8.3f} {gt:>6} {spread:>13.3f}  {worst}")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("types", "reconcile"):
        print(__doc__)
        sys.exit(1)
    with Session() as session:
        {"types": cmd_types, "reconcile": cmd_reconcile}[sys.argv[1]](session)


if __name__ == "__main__":
    main()
