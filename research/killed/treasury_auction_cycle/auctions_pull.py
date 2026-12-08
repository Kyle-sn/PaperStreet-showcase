"""
Stage-2 auction calendar pull and structural checks for treasury_auction_cycle (workflow 1.4,
2.2). No returns are computed and no prices are printed.

    python -m research.killed.treasury_auction_cycle.auctions_pull pull     # download (idempotent)
    python -m research.killed.treasury_auction_cycle.auctions_pull check    # structure checks

pull   Every Note and Bond auction from Treasury Fiscal Data (`auctions_query`), stored
       byte-for-byte under data/raw/treasury/ with a sha256 manifest. A file already on disk is
       never re-downloaded or overwritten.
check  Structure only: row counts by term (test auctions under $1B, TIPS and FRNs dropped at load), duplicate CUSIPs, announcement date present and
       strictly before the auction date, offering size present, auction date gaps, and the
       two-cluster shape (workflow 1.5).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "treasury"
MANIFEST = RAW / "MANIFEST.json"
URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
START = "2009-01-01"
TYPES = ("Note", "Bond")
PAGE = 10000
MIN_OFFERING = 1_000_000_000
TENORS = (2, 3, 5, 7, 10, 20, 30)


def nominal_tenor(security_term: str) -> str | None:
    """The auction's own tenor: remaining maturity at auction, rounded to the nearest standard
    tenor. "9-Year 10-Month" is a 10-year reopening, "1-Year 11-Month" a 2-year. Not
    `original_security_term`, which is the tenor the reopened security was first issued at (the
    monthly 2-year can reopen an old 5-year)."""
    m = re.match(r"(\d+)-Year(?: (\d+)-Month)?$", str(security_term))
    if not m:
        return None
    months = 12 * int(m.group(1)) + int(m.group(2) or 0)
    return f"{min(TENORS, key=lambda t: abs(months - 12 * t))}-Year"

# Mid-month refunding cluster vs end-of-month cluster (workflow 1.5). The 20-year is in neither:
# it auctions about a week after the refunding week and exists only from 2020-05 (D10).
MID_TERMS = {"3-Year", "10-Year", "30-Year"}
END_TERMS = {"2-Year", "5-Year", "7-Year"}


def _fetch(security_type: str) -> bytes:
    q = urllib.parse.urlencode({
        "filter": f"security_type:eq:{security_type},auction_date:gte:{START}",
        "sort": "auction_date",
        "page[size]": PAGE,
    })
    # curl, not urllib: it trusts the macOS system store, which Python's bundled CA list lacks
    # behind a TLS-inspecting network.
    return subprocess.run(["curl", "-sSf", "-m", "60", f"{URL}?{q}"],
                          check=True, capture_output=True).stdout


def pull() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    for t in TYPES:
        path = RAW / f"auctions_{t.lower()}.json"
        if path.exists():
            print(f"{path.name}: on disk, skipped")
            continue
        body = _fetch(t)
        n = len(json.loads(body)["data"])
        path.write_bytes(body)
        manifest[path.name] = {"sha256": hashlib.sha256(body).hexdigest(), "rows": n}
        print(f"{path.name}: {n} rows")
    MANIFEST.write_text(json.dumps(manifest, indent=2))


def load() -> pd.DataFrame:
    """Coupon auctions with point-in-time fields, one row per auction, sorted by auction date."""
    rows = []
    for t in TYPES:
        rows += json.loads((RAW / f"auctions_{t.lower()}.json").read_text())["data"]
    df = pd.DataFrame(rows)
    df = df.replace("null", pd.NA)
    for c in ("auction_date", "announcemt_date", "issue_date"):
        df[c] = pd.to_datetime(df[c])
    df["offering_amt"] = pd.to_numeric(df["offering_amt"])
    df = df.rename(columns={"announcemt_date": "announce_date"})
    # Reopenings carry their remaining maturity in security_term ("9-Year 10-Month"); the
    # auction's own tenor places them in a cluster (nominal_tenor). $25M offerings are Treasury
    # test auctions, not supply. TIPS and the FRN are different instruments on their own calendars.
    df = df[df.offering_amt >= MIN_OFFERING].copy()
    # TIPS and the 2-year FRN share the Note/Bond types
    df = df[(df.inflation_index_security != "Yes") & (df.floating_rate != "Yes")].copy()
    df["term"] = df["security_term"].map(nominal_tenor)
    df["cluster"] = df["term"].map(
        lambda s: "mid" if s in MID_TERMS else "end" if s in END_TERMS else "other")
    return df.sort_values("auction_date").reset_index(drop=True)


def check() -> None:
    df = load()
    print(f"rows {len(df)}, {df.auction_date.min().date()} to {df.auction_date.max().date()}")
    print(df.groupby(["term", "cluster"]).size().to_string())
    print("duplicate CUSIP+auction_date:", int(df.duplicated(["cusip", "auction_date"]).sum()))
    print("missing announce_date:", int(df.announce_date.isna().sum()))
    lead = (df.auction_date - df.announce_date).dt.days
    print("announce -> auction lead days:", lead.describe()[["min", "50%", "max"]].to_dict())
    print("announce not before auction:", int((lead <= 0).sum()))
    print("missing offering_amt:", int(df.offering_amt.isna().sum()))
    main = df[df.cluster != "other"].copy()
    main["ym"] = main.auction_date.dt.to_period("M")
    per = main.groupby(["ym", "cluster"]).size().unstack(fill_value=0)
    print("months with no mid cluster:", int((per.get("mid", 0) == 0).sum()),
          "| no end cluster:", int((per.get("end", 0) == 0).sum()), "of", len(per))
    print("auctions outside 2010-06-07 onward:", int((df.auction_date < "2010-06-07").sum()))


if __name__ == "__main__":
    {"pull": pull, "check": check}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
