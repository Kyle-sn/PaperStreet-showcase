"""
IBKR daily-bar depth and entitlement probe for stress_residual_reversal
(RESEARCH_WORKFLOW_stress_residual_reversal.md, section 2.4). Depth only: no
returns are computed and nothing is written to market_data_bars.

What it answers, per instrument:
- earliest reachable daily bar and bar count for TRADES (split-adjusted) and
  ADJUSTED_LAST (split + dividend adjusted),
- whether the series has degenerate bars (open==high==low==close, volume==0),
  the failure shape documented for futures in IBKR_NOTES.md,
- whether a closed (delisted) name resolves at all (IBKR_NOTES.md says no).

The probe set is fixed here, not screened. It is a depth/entitlement check, not
a universe: the strategy universe comes from the rules in workflow section 2.1.

    python -m research.killed.stress_residual_reversal.ibkr_depth_probe

Requires Gateway/TWS up. Uses the research client id; serial requests with the
sliding-window pacer (60 requests / 10 minutes).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import pandas as pd
from ibapi.contract import Contract

from research.session import Session

_req_id = 3200
MAX_REQUESTS = 55
WINDOW_SECONDS = 600
DURATIONS = ["30 Y", "20 Y", "15 Y", "10 Y", "5 Y"]


@dataclass(frozen=True)
class Probe:
    symbol: str
    sec_type: str = "STK"
    exchange: str = "SMART"
    primary_exchange: str = ""
    purpose: str = ""


# Hedge / market / sector instruments are Tier 1 in docs/UNIVERSE.md. The single
# names are a depth check on liquid large caps (fixed list, chosen for
# availability of old history, not for return behavior). SIVB and FRC are closed
# names, included only to confirm IBKR serves nothing for them.
PROBES = [
    Probe("SPY", purpose="market / hedge"),
    Probe("QQQ", purpose="market / hedge"),
    Probe("XLK", purpose="sector"),
    Probe("XLF", purpose="sector"),
    Probe("XLE", purpose="sector"),
    Probe("VIX", sec_type="IND", exchange="CBOE", purpose="stress conditioner"),
    Probe("AAPL", purpose="single-name depth"),
    Probe("MSFT", purpose="single-name depth"),
    Probe("NVDA", purpose="single-name depth (10:1 split 2024)"),
    Probe("TSLA", purpose="single-name depth"),
    Probe("SIVB", purpose="closed name: expect no data"),
    Probe("FRC", purpose="closed name: expect no data"),
]


class Pacer:
    """Sliding-window limiter for historical requests."""

    def __init__(self):
        self._stamps: list[float] = []

    def wait(self):
        now = time.time()
        self._stamps = [t for t in self._stamps if t > now - WINDOW_SECONDS]
        if len(self._stamps) >= MAX_REQUESTS:
            time.sleep(self._stamps[0] + WINDOW_SECONDS - now + 1.0)
        self._stamps.append(time.time())


def _contract(p: Probe) -> Contract:
    c = Contract()
    c.symbol = p.symbol
    c.secType = p.sec_type
    c.exchange = p.exchange
    c.currency = "USD"
    if p.primary_exchange:
        c.primaryExchange = p.primary_exchange
    return c


def _fetch(app, contract: Contract, duration: str, what: str, timeout: int = 20):
    # IBApp.error() does not set the historical-data event, so a rejected request
    # (e.g. 200 no security definition) only ends at the timeout. Keep it short.
    global _req_id
    _req_id += 1  # a reused id after a timeout triggers error 322 on the next request
    app.cancelHistoricalData(_req_id - 1)
    app.historical_data = []
    app._historical_data_event.clear()
    app.reqHistoricalData(
        reqId=_req_id, contract=contract, endDateTime="", durationStr=duration,
        barSizeSetting="1 day", whatToShow=what, useRTH=1, formatDate=1,
        keepUpToDate=False, chartOptions=[],
    )
    if not app._historical_data_event.wait(timeout=timeout) or not app.historical_data:
        return None
    df = pd.DataFrame(app.historical_data)
    df["datetime"] = pd.to_datetime(df["datetime"], format="%Y%m%d")
    return df.set_index("datetime").sort_index()


def _probe_one(app, pacer: Pacer, p: Probe, what: str):
    """Largest duration that returns data, or None."""
    # A closed name fails identically at every duration, so try once.
    for dur in DURATIONS[:1] if p.purpose.startswith("closed") else DURATIONS:
        pacer.wait()
        df = _fetch(app, _contract(p), dur, what)
        if df is not None and not df.empty:
            return df, dur
    return None, None


def _flat_bars(df: pd.DataFrame) -> int:
    return int(((df.open == df.high) & (df.high == df.low) & (df.low == df.close)
                & (df.volume == 0)).sum())


def main():
    pacer = Pacer()
    with Session() as session:
        app = session._app
        print(f"{'symbol':6} {'what':14} {'dur':5} {'bars':>6} {'first':10} {'last':10} {'flat':>5}  purpose")
        for p in PROBES:
            for what in ("TRADES", "ADJUSTED_LAST"):
                if p.sec_type == "IND" and what == "ADJUSTED_LAST":
                    continue
                df, dur = _probe_one(app, pacer, p, what)
                if df is None:
                    print(f"{p.symbol:6} {what:14} {'-':5} {0:>6} {'-':10} {'-':10} {'-':>5}  {p.purpose}")
                    continue
                flat = _flat_bars(df) if p.sec_type != "IND" else 0
                print(f"{p.symbol:6} {what:14} {dur:5} {len(df):>6} "
                      f"{df.index.min().date()} {df.index.max().date()} {flat:>5}  {p.purpose}")


if __name__ == "__main__":
    main()
