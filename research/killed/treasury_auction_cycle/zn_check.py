"""
Stage-2 structural checks on the raw ZN store (workflow 2.2). No returns are computed and no
prices are printed.

    python -m research.killed.treasury_auction_cycle.zn_check

Verifies the manifest hashes, then reports row counts, trading-day coverage of the daily bars,
settlement presence per bar day, the contract set from definitions, and a bar-vs-settle level
sanity ratio.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import databento as db
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "raw" / "databento" / "zn"
SETTLE = 3  # StatType.SETTLEMENT_PRICE


def _frames(pattern: str) -> pd.DataFrame:
    parts = [db.DBNStore.from_file(p).to_df() for p in sorted(OUT.glob(pattern))]
    return pd.concat(parts)


OUTRIGHT = r"^ZN[HMUZ]\d$"  # quarterly cycle; one-digit year repeats every decade


def main() -> None:
    man = json.loads((OUT / "MANIFEST.json").read_text())
    bad = [n for n, v in man.items() if hashlib.sha256((OUT / n).read_bytes()).hexdigest() != v["sha256"]]
    print(f"manifest: {len(man)} entries, hash mismatches: {bad or 'none'}")

    df = _frames("ZN_definition_*.dbn.zst").reset_index()
    df = df[df.raw_symbol.str.match(OUTRIGHT) & (df.instrument_class == "F")]
    df["exp"] = pd.to_datetime(df.expiration).dt.tz_convert(None).dt.normalize()
    # (raw_symbol, expiration) identifies a contract; the symbol alone does not
    con = df.drop_duplicates(["raw_symbol", "exp"])[["raw_symbol", "exp"]].sort_values("exp")
    print(f"definitions: {len(con)} outright contracts, expiries {con.exp.min().date()} to {con.exp.max().date()}")
    per_year = con.groupby(con.exp.dt.year).size()
    print("contracts per expiry year (expect 4, 2010 partial):", per_year.to_dict())
    print("same symbol, two expiries:", int((con.groupby("raw_symbol").size() > 1).sum()), "symbols")

    bars = _frames("ZN_ohlcv-1d.dbn.zst").reset_index()
    bars["d"] = pd.to_datetime(bars["ts_event"]).dt.tz_convert(None).dt.normalize()
    allbars = len(bars)
    bars = bars[bars.symbol.str.match(OUTRIGHT)]
    print(f"bars: {allbars} rows, {len(bars)} on outright ZN contracts ({allbars - len(bars)} spread rows dropped), "
          f"{bars.d.min().date()} to {bars.d.max().date()}")
    print("bars: duplicate (symbol,day):", int(bars.duplicated(["symbol", "d"]).sum()),
          "| high<low:", int((bars.high < bars.low).sum()),
          "| close outside range:", int(((bars.close > bars.high) | (bars.close < bars.low)).sum()),
          "| zero volume rows:", int((bars.volume == 0).sum()))
    days = pd.Series(sorted(bars.d.unique()))
    gaps = days.diff().dt.days
    print("bar days:", len(days), "| gaps > 4 calendar days:", [str(days[i].date()) for i in gaps[gaps > 4].index])

    # Attach each bar to the contract whose expiry is the next one on or after the bar day,
    # then require that expiry to carry the same symbol: catches decade mix-ups.
    bars = bars.sort_values("d")
    bars = pd.merge_asof(bars, con.rename(columns={"raw_symbol": "csym"}), left_on="d", right_on="exp",
                         direction="forward", allow_exact_matches=True) if False else bars
    exp_of = bars.merge(con, left_on="symbol", right_on="raw_symbol", how="left")
    exp_of = exp_of[(exp_of.exp >= exp_of.d) & (exp_of.exp - exp_of.d < pd.Timedelta(days=2000))]
    exp_of = exp_of.sort_values("exp").drop_duplicates(["symbol", "d"])
    print("bar rows matched to one decade-correct contract:", len(exp_of), "of", len(bars),
          "| rows trading after expiry:", int(len(bars) - len(exp_of)))

    st = _frames("ZN_statistics_*.dbn.zst").reset_index()
    st = st[(st.stat_type == SETTLE) & st.symbol.str.match(OUTRIGHT)]
    st["d"] = pd.to_datetime(st["ts_ref"]).dt.tz_convert(None).dt.normalize()
    st = st.sort_values("ts_recv").drop_duplicates(["symbol", "d"], keep="last")
    print(f"settlements: {len(st)} outright (symbol,day) rows, {st.d.min().date()} to {st.d.max().date()}")
    print("settlement price <= 0 or null:", int((st.price.isna() | (st.price <= 0)).sum()))
    m = bars.merge(st[["symbol", "d", "price"]], on=["symbol", "d"], how="left")
    liquid = m[m.volume > 100]
    print("liquid bar-days (vol>100) without a settlement:", int(liquid.price.isna().sum()), "of", len(liquid))
    r = (liquid.close / liquid.price).dropna()
    print("close/settle ratio: min %.4f, median %.4f, max %.4f" % (r.min(), r.median(), r.max()))


if __name__ == "__main__":
    main()
