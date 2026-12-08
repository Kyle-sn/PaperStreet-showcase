"""
Front-month ZN daily series from the raw Databento store (workflow 2.2, 3). Settlement-based:
the daily bars are UTC days, not CME trade dates (DATA_MODEL.md).

Per trading day: the front contract (rolled 3 trading days before first notice, the project roll
rule), and `dpnl`, the dollar change of one LONG contract held from the previous settle to this
one. `dpnl` uses the contract that was front yesterday, so a position held across a roll has no
jump: the roll itself (sell old, buy new, both at that day's settle) is a cost, not a P&L term.
"""

from __future__ import annotations

import databento as db
import pandas as pd

from research.killed.treasury_auction_cycle.pit_check import OUT, zn_trade_dates

OUTRIGHT = r"^ZN[HMUZ]\d$"
ROLL_BDAYS_BEFORE_FND = 3
START = pd.Timestamp("2010-06-07")
POINT_VALUE = 1000.0       # $ per full price point; tick 1/64 point = $15.625
TICK_VALUE = POINT_VALUE / 64


def contracts() -> pd.DataFrame:
    """One row per contract: symbol, expiry (last trade), expiry month. A contract is
    (symbol, expiry): the one-digit year repeats every decade."""
    df = pd.concat([db.DBNStore.from_file(p).to_df() for p in sorted(OUT.glob("ZN_definition_*.dbn.zst"))])
    df = df.reset_index()
    df = df[df.raw_symbol.str.match(OUTRIGHT) & (df.instrument_class == "F")]
    df["exp"] = pd.to_datetime(df.expiration).dt.tz_convert(None).dt.normalize()
    df["em"] = df.exp.dt.to_period("M")  # definitions hold one-day-apart revisions of an expiry
    return (df.sort_values("ts_recv").drop_duplicates(["raw_symbol", "em"], keep="last")
              [["raw_symbol", "exp", "em"]].rename(columns={"raw_symbol": "symbol"})
              .sort_values("exp").reset_index(drop=True))


def settlements() -> pd.DataFrame:
    """(symbol, d, price, good): the latest real settle per contract-day; 0.0 is a placeholder."""
    st = pd.concat([db.DBNStore.from_file(p).to_df() for p in sorted(OUT.glob("ZN_statistics_*.dbn.zst"))])
    st = st.reset_index()
    st = st[(st.stat_type == 3) & st.symbol.str.match(OUTRIGHT)].copy()
    st["d"] = pd.to_datetime(st.ts_ref).dt.tz_convert(None).dt.normalize()
    st["good"] = st.price > 0
    st = st.sort_values(["good", "ts_recv"]).drop_duplicates(["symbol", "d"], keep="last")
    return st[["symbol", "d", "price", "good"]]


def roll_calendar(con: pd.DataFrame, all_days: pd.DatetimeIndex) -> pd.DataFrame:
    """Add fnd (first notice: last business day of the month before the expiry month) and roll
    (3 trading days earlier). Contracts whose first notice precedes the data are dropped."""
    pos = pd.Series(range(len(all_days)), index=all_days)
    fnd = []
    for em in con.em:
        prev_end = (em - 1).to_timestamp(how="end").normalize()
        if prev_end > all_days[-1]:  # beyond the data: last weekday of the prior month
            fnd.append(prev_end if prev_end.dayofweek < 5 else prev_end - pd.offsets.BDay(1))
        else:
            earlier = all_days[all_days <= prev_end]
            fnd.append(earlier[-1] if len(earlier) else pd.NaT)
    con = con.assign(fnd=fnd)
    con = con[con.fnd.notna()].reset_index(drop=True)
    con["roll"] = [all_days[pos[f] - ROLL_BDAYS_BEFORE_FND] if f in pos.index
                   else f - pd.offsets.BDay(ROLL_BDAYS_BEFORE_FND) for f in con.fnd]
    return con


def build_front(end: pd.Timestamp | None = None) -> pd.DataFrame:
    """Daily frame indexed by trade date: symbol, exp, settle, rolled, dpnl (see module doc)."""
    all_days = zn_trade_dates()
    con = roll_calendar(contracts(), all_days)
    con = con[con.exp > START].reset_index(drop=True)
    days = all_days[all_days >= START]
    if end is not None:
        days = days[days <= end]
    rows = []
    for d in days:
        live = con[con.roll > d]
        rows.append((d, live.symbol.iloc[0], live.exp.iloc[0]))
    f = pd.DataFrame(rows, columns=["d", "symbol", "exp"]).set_index("d")
    return attach_pnl(f, settlements())


def attach_pnl(f: pd.DataFrame, st: pd.DataFrame) -> pd.DataFrame:
    """Add settle (of today's front), rolled, dpnl to a (d -> symbol) frame. Pure; tested."""
    px = st[st.good].set_index(["symbol", "d"]).price
    f = f.copy()
    f["settle"] = [px.get((s, d), float("nan")) for d, s in zip(f.index, f.symbol)]
    prev = f.symbol.shift(1)
    f["rolled"] = (f.symbol != prev) & prev.notna()
    # change of yesterday's front contract, both ends at its own settles; yesterday's settle of
    # yesterday's front is just last row's `settle`
    today = pd.Series([px.get((s, d), float("nan")) for d, s in zip(f.index, prev)], index=f.index)
    f["dpnl"] = (today - f.settle.shift(1)) * POINT_VALUE
    missing = f.dpnl.iloc[1:].isna() | f.settle.isna()
    if missing.any():  # a hole must never become a zero-P&L day
        raise ValueError(f"missing settles on {list(f.index[1:][missing.iloc[1:].values][:5])} ...")
    f["dpnl"] = f["dpnl"].fillna(0.0)
    return f
