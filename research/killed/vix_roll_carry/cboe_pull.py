"""
Stage-2 data pull and structural checks for vix_roll_carry (workflow 1.4, 2.2). No returns
are computed and no prices are printed.

    python -m research.killed.vix_roll_carry.cboe_pull pull     # download raw files (idempotent)
    python -m research.killed.vix_roll_carry.cboe_pull check    # integrity checks on the raw store

pull   Monthly VX contract files from Cboe CFE and the VIX index history, stored byte-for-byte
       under data/raw/cboe/ with a sha256 manifest. Two sources, both public:
       - archive (contracts expiring 2004-2013): one CSV per contract, CFE_<code><yy>_VX.csv
       - current (contracts expiring 2013+): the product list JSON names one CSV per contract;
         weekly contracts (duration_type "W") are skipped (integrity check 2).
       A file already on disk is never re-downloaded or overwritten.
check  Structure only: row counts, duplicate and missing dates, settle inside the day's range,
       last trade date vs the published expiry and vs the expiry rule, overlap agreement where a
       contract appears in both sources, and the 2007-03-26 price-scale change (reported as a
       level ratio before vs after, not as prices).
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "cboe"
ARCHIVE_DIR = RAW / "vx_archive"
CURRENT_DIR = RAW / "vx_current"
INDEX_DIR = RAW / "indices"
MANIFEST = RAW / "MANIFEST.json"

ARCHIVE_URL = "https://cdn.cboe.com/resources/futures/archive/volume-and-price/CFE_{code}{yy}_VX.csv"
LIST_URL = "https://www.cboe.com/us/futures/market_statistics/historical_data/product/list/VX/"
CURRENT_BASE = "https://cdn.cboe.com/"
VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"

MONTH_CODES = "FGHJKMNQUVXZ"
ARCHIVE_YEARS = range(2004, 2014)
MULTIPLIER_CHANGE = pd.Timestamp("2007-03-26")
UA = {"User-Agent": "Mozilla/5.0 (PaperStreet research data pull)"}


def _get(url: str, tries: int = 4) -> bytes | None:
    """Body of `url`, or None on 404 / empty body. Retries other errors with backoff."""
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                body = r.read()
            return body or None
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            err = e
        except (urllib.error.URLError, TimeoutError) as e:
            err = e
        time.sleep(2 ** i)
    raise RuntimeError(f"giving up on {url}: {err}")


def _save(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(body)
    tmp.rename(path)


def pull() -> None:
    fetched = skipped = missing = 0

    for yy in ARCHIVE_YEARS:
        for code in MONTH_CODES:
            name = f"CFE_{code}{yy % 100:02d}_VX.csv"
            path = ARCHIVE_DIR / name
            if path.exists():
                skipped += 1
                continue
            body = _get(ARCHIVE_URL.format(code=code, yy=f"{yy % 100:02d}"))
            if body is None or not body.startswith(b"Trade Date"):
                missing += 1
                continue
            _save(path, body)
            fetched += 1

    listing = _get(LIST_URL)
    _save(RAW / "vx_product_list.json", listing)  # the listing is refreshed; contract files are not
    rows = [r for yr in json.loads(listing).values() for r in yr if r["duration_type"] == "M"]
    for r in rows:
        path = CURRENT_DIR / Path(r["path"]).name
        if path.exists():
            skipped += 1
            continue
        body = _get(CURRENT_BASE + r["path"])
        if body is None or not body.startswith(b"Trade Date"):
            missing += 1
            continue
        _save(path, body)
        fetched += 1

    # The index history is a single growing file: keep one dated snapshot per pull day.
    vix_path = INDEX_DIR / f"VIX_History_{date.today():%Y-%m-%d}.csv"
    if not vix_path.exists():
        _save(vix_path, _get(VIX_URL))
        fetched += 1

    _write_manifest()
    print(f"fetched {fetched} | already on disk {skipped} | not published {missing}")


def _write_manifest() -> None:
    files = sorted(p for p in RAW.rglob("*") if p.is_file() and p.name != MANIFEST.name)
    entries = {
        str(p.relative_to(RAW)): {
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "bytes": p.stat().st_size,
        }
        for p in files
    }
    old = json.loads(MANIFEST.read_text())["files"] if MANIFEST.exists() else {}
    changed = [k for k in old if k in entries and old[k]["sha256"] != entries[k]["sha256"]
               and not k.startswith("vx_product_list")]
    if changed:
        sys.exit(f"raw files changed on disk since the last manifest: {changed}")
    MANIFEST.write_text(json.dumps({
        "generated": date.today().isoformat(),
        "sources": {"archive": ARCHIVE_URL, "list": LIST_URL, "vix": VIX_URL},
        "files": entries,
    }, indent=1))


# --- checks ---------------------------------------------------------------------------------

def vix_expiry(year: int, month: int) -> date:
    """Rule expiry of the VX contract for (year, month): the Wednesday 30 days before the
    third Friday of the following calendar month. Holiday exceptions (the SPX expiry moved, or
    the Wednesday a holiday) are not modelled here; they surface as mismatches against the
    published dates and are listed for review."""
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    first = date(ny, nm, 1)
    third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    return third_friday - timedelta(days=30)


COLUMNS = ["Trade Date", "Futures", "Open", "High", "Low", "Close", "Settle", "Change",
           "Total Volume", "EFP", "Open Interest"]


def _load(path: Path) -> pd.DataFrame:
    # A few 2004-05 archive files carry a trailing 12th text field on some rows; it is read
    # into "extra" and counted by check(), never silently dropped.
    with path.open(newline="") as f:
        rows = list(csv.reader(f))[1:]
    width = len(COLUMNS) + 1
    df = pd.DataFrame([(r + [None] * width)[:width] for r in rows if r],
                      columns=COLUMNS + ["extra"])
    df["extra"] = df["extra"].replace("", None)
    for col in COLUMNS[2:]:
        df[col] = pd.to_numeric(df[col].str.strip(), errors="coerce")
    df["Trade Date"] = pd.to_datetime(df["Trade Date"], format="mixed")
    return df


def load_contracts() -> pd.DataFrame:
    """One row per (contract expiry, trade date, source), raw columns kept."""
    listing = json.loads((RAW / "vx_product_list.json").read_text())
    by_file = {Path(r["path"]).name: pd.Timestamp(r["expire_date"])
               for yr in listing.values() for r in yr if r["duration_type"] == "M"}
    frames = []
    for p in sorted(ARCHIVE_DIR.glob("*.csv")):
        code, yy = p.name[4], int(p.name[5:7])
        df = _load(p)
        df["contract"] = pd.Timestamp(vix_expiry(2000 + yy, MONTH_CODES.index(code) + 1))
        df["published_expiry"] = pd.NaT
        df["source"] = "archive"
        frames.append(df)
    for p in sorted(CURRENT_DIR.glob("*.csv")):
        df = _load(p)
        df["contract"] = by_file[p.name]
        df["published_expiry"] = by_file[p.name]
        df["source"] = "current"
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


def check() -> None:
    df = load_contracts()
    report: dict[str, object] = {}

    for src, g in df.groupby("source"):
        report[f"{src}: files"] = g.groupby("contract").ngroups
        report[f"{src}: rows"] = len(g)
        report[f"{src}: trade-date span"] = f"{g['Trade Date'].min():%Y-%m-%d} to {g['Trade Date'].max():%Y-%m-%d}"
        extra = g["extra"].notna()
        report[f"{src}: rows with a 12th field"] = (
            f"{int(extra.sum())}, last trade date {g.loc[extra, 'Trade Date'].max():%Y-%m-%d}"
            if extra.any() else 0)
        report[f"{src}: duplicate (contract, date) rows"] = int(g.duplicated(["contract", "Trade Date"]).sum())
        report[f"{src}: missing settle"] = int(g["Settle"].isna().sum())
        report[f"{src}: zero or negative settle"] = int((g["Settle"] <= 0).sum())
        has_range = (g["High"] > 0) & (g["Low"] > 0)
        outside = has_range & ((g["Settle"] > g["High"] + 1e-9) | (g["Settle"] < g["Low"] - 1e-9))
        report[f"{src}: settle outside [low, high] (rows with a range)"] = f"{int(outside.sum())} of {int(has_range.sum())}"

    # Expiry calendar (check 3): last trade date per contract vs rule, and vs published.
    last = df.groupby(["source", "contract"])["Trade Date"].max().reset_index()
    cur = last[last.source == "current"]
    pub = df[df.source == "current"].groupby("contract")["published_expiry"].first()
    rule_vs_pub = [f"{c:%Y-%m-%d}" for c in pub.index
                   if pd.Timestamp(vix_expiry(*_contract_month(c))) != c]
    report["current: published expiry != rule"] = rule_vs_pub or "none"
    lt_vs_pub = cur[(cur["Trade Date"] != cur["contract"]) & (cur["contract"] <= df["Trade Date"].max())]
    report["current: last trade date != published expiry (expired contracts)"] = (
        [f"{c:%Y-%m-%d} last {d:%Y-%m-%d}" for c, d in zip(lt_vs_pub.contract, lt_vs_pub["Trade Date"])] or "none")
    arc = last[last.source == "archive"]
    arc_off = arc[(arc["Trade Date"] - arc["contract"]).abs() > pd.Timedelta(days=0)]
    report["archive: last trade date != rule expiry"] = (
        [f"{c:%Y-%m-%d} last {d:%Y-%m-%d}" for c, d in zip(arc_off.contract, arc_off["Trade Date"])] or "none")

    # Overlap agreement where a contract appears in both sources (structure: same dates, same settles).
    a = df[df.source == "archive"].set_index(["contract", "Trade Date"])["Settle"]
    c = df[df.source == "current"].set_index(["contract", "Trade Date"])["Settle"]
    both = a.index.intersection(c.index)
    report["overlap: (contract, date) rows in both sources"] = len(both)
    if len(both):
        report["overlap: settle disagreements"] = int((a.loc[both] - c.loc[both]).abs().gt(1e-6).sum())

    # Multiplier change (check 1): ratio of median settle level in the 60 trade dates before vs after.
    arc_rows = df[df.source == "archive"]
    before = arc_rows[arc_rows["Trade Date"] < MULTIPLIER_CHANGE].sort_values("Trade Date").tail(60 * 6)
    after = arc_rows[arc_rows["Trade Date"] >= MULTIPLIER_CHANGE].sort_values("Trade Date").head(60 * 6)
    if len(before) and len(after):
        report["multiplier: median settle level ratio, before/after 2007-03-26"] = round(
            before["Settle"].median() / after["Settle"].median(), 2)

    # Coverage: VX trade dates vs VIX index dates over the development start onward.
    vix_file = max(INDEX_DIR.glob("VIX_History_*.csv"))
    vix = pd.read_csv(vix_file, usecols=["DATE"])
    vix_dates = set(pd.to_datetime(vix["DATE"], format="%m/%d/%Y"))
    vx_dates = set(df["Trade Date"])
    lo, hi = pd.Timestamp("2007-04-02"), df["Trade Date"].max()
    vix_in = {d for d in vix_dates if lo <= d <= hi}
    vx_in = {d for d in vx_dates if lo <= d <= hi}
    report["coverage: VIX index dates with no VX row (2007-04-02 on)"] = sorted(f"{d:%Y-%m-%d}" for d in vix_in - vx_in) or "none"
    report["coverage: VX dates with no VIX index row (2007-04-02 on)"] = sorted(f"{d:%Y-%m-%d}" for d in vx_in - vix_in) or "none"
    report["vix index file"] = vix_file.name

    # Contracts listed per trade date: the held-contract rule needs at least two monthlies.
    per_day = df.drop_duplicates(["contract", "Trade Date"]).groupby("Trade Date").size()
    per_day = per_day[per_day.index >= lo]
    report["listed monthlies per trade date (2007-04-02 on): min / median"] = f"{per_day.min()} / {per_day.median():.0f}"

    # The same quality checks restricted to the contracts the strategy can hold: the nearest two
    # monthlies on each date (calendar days to expiry measured against the last trade date).
    exp = df.groupby(["source", "contract"])["Trade Date"].transform("max")
    df["dte"] = (exp - df["Trade Date"]).dt.days
    df["rank"] = df.groupby(["source", "Trade Date"])["dte"].rank(method="first")
    near = df[(df["rank"] <= 2) & (df["Trade Date"] >= lo)]
    for src, g in near.groupby("source"):
        bad = g[g["Settle"] <= 0]
        report[f"{src} near-two: zero or negative settle"] = (
            [f"{d:%Y-%m-%d}" for d in bad["Trade Date"]] or "none")
        has_range = (g["High"] > 0) & (g["Low"] > 0)
        out = has_range & ((g["Settle"] > g["High"] + 1e-9) | (g["Settle"] < g["Low"] - 1e-9))
        report[f"{src} near-two: settle outside [low, high]"] = f"{int(out.sum())} of {int(has_range.sum())}"
        report[f"{src} near-two: rows with no traded range"] = int((~has_range).sum())

    # Where do zero settles sit? Days to expiry and whether the day traded.
    zero = df[df["Settle"] <= 0]
    report["zero settles: days-to-expiry min / median"] = f"{zero['dte'].min()} / {zero['dte'].median():.0f}"
    report["zero settles: with nonzero volume"] = int((zero["Total Volume"] > 0).sum())

    # Overlap disagreement: scale (ratio) and size in ticks, plus whether volume/OI agree.
    if len(both):
        ai = df[df.source == "archive"].set_index(["contract", "Trade Date"]).loc[both]
        ci = df[df.source == "current"].set_index(["contract", "Trade Date"]).loc[both]
        ok = (ai["Settle"] > 0) & (ci["Settle"] > 0)
        ratio = (ai["Settle"] / ci["Settle"])[ok]
        ticks = ((ai["Settle"] - ci["Settle"]).abs() / 0.05)[ok]
        report["overlap: archive/current settle ratio, median [min, max]"] = (
            f"{ratio.median():.4f} [{ratio.min():.4f}, {ratio.max():.4f}]")
        report["overlap: |difference| in 0.05 ticks, median / 95th pct / max"] = (
            f"{ticks.median():.2f} / {ticks.quantile(0.95):.2f} / {ticks.max():.2f}")
        report["overlap: volume agrees / open interest agrees"] = (
            f"{int((ai['Total Volume'] == ci['Total Volume']).sum())} / "
            f"{int((ai['Open Interest'] == ci['Open Interest']).sum())} of {len(both)}")
        report["overlap: trade-date span"] = (
            f"{min(d for _, d in both):%Y-%m-%d} to {max(d for _, d in both):%Y-%m-%d}")

    for k, v in report.items():
        if isinstance(v, list) and len(v) > 12:
            v = f"{len(v)} items, first: {v[:12]}"
        print(f"{k}: {v}")


def _contract_month(expiry: pd.Timestamp) -> tuple[int, int]:
    """(year, month) of the contract whose rule expiry is nearest `expiry`. Expiry falls in the
    contract month itself (mid-month Wednesday), so this is the expiry's own month."""
    return expiry.year, expiry.month


if __name__ == "__main__":
    {"pull": pull, "check": check}[sys.argv[1]]()
