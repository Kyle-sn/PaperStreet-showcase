"""
Macro release calendar for confound tagging (workflow 1.8 item 1, 2.2). No returns are computed.

    python -m research.killed.treasury_auction_cycle.macro_calendar pull     # FOMC pages (idempotent)
    python -m research.killed.treasury_auction_cycle.macro_calendar check

FOMC: federalreserve.gov historical year pages (2009-2020) and the calendars page (2021 on),
stored as fetched under data/raw/fomc/ with a sha256 manifest. The event date is the last day
of the meeting, which is the statement date. `scheduled` is False for conference calls,
"unscheduled" meetings and notation votes: only scheduled meetings were known in advance, so
only they may be used to exclude a window at entry.

CPI (FRED release 10) and Employment Situation (release 50): FRED release dates, raw JSON under
data/raw/macro/. The BLS site refuses scripted requests, so it is not used. The key is read from
$FRED_API_KEY or ~/.config/fred/api_key and is never printed or stored. FRED lists the date a
release actually came out, so shutdown-delayed releases (2013, 2025) appear at their delayed
date; the original schedule is not recoverable here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
FOMC = ROOT / "data" / "raw" / "fomc"
MACRO = ROOT / "data" / "raw" / "macro"
FRED_RELEASES = {"cpi": 10, "empsit": 50}
BASE = "https://www.federalreserve.gov/monetarypolicy/"
HIST_YEARS = range(2009, 2021)
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
MON = {m: i + 1 for i, m in enumerate(MONTHS)}
MON.update({m[:3]: i + 1 for i, m in enumerate(MONTHS)})


def _curl(url: str, dest: Path) -> None:
    # curl, not urllib: see auctions_pull._fetch
    body = subprocess.run(["curl", "-sSf", "-m", "60", "-A", "Mozilla/5.0", url],
                          check=True, capture_output=True).stdout
    dest.write_bytes(body)


def _fred_key() -> str:
    key = os.environ.get("FRED_API_KEY")
    kf = Path.home() / ".config" / "fred" / "api_key"
    if not key and kf.exists():
        key = kf.read_text().strip()
    if not key:
        sys.exit("No FRED key: set FRED_API_KEY or write ~/.config/fred/api_key")
    return key


def pull_fred() -> None:
    MACRO.mkdir(parents=True, exist_ok=True)
    mf = MACRO / "MANIFEST.json"
    manifest = json.loads(mf.read_text()) if mf.exists() else {}
    for name, rid in FRED_RELEASES.items():
        path = MACRO / f"fred_{name}_release_dates.json"
        if path.exists():
            continue
        url = ("https://api.stlouisfed.org/fred/release/dates?release_id=%d&realtime_start=1990-01-01"
               "&include_release_dates_with_no_data=true&limit=10000&sort_order=asc&file_type=json"
               "&api_key=%s" % (rid, _fred_key()))
        body = subprocess.run(["curl", "-sSf", "-m", "60", url], check=True, capture_output=True).stdout
        path.write_bytes(body)
        manifest[path.name] = {"sha256": hashlib.sha256(body).hexdigest(), "release_id": rid,
                               "rows": len(json.loads(body)["release_dates"])}
        print(f"{path.name}: {manifest[path.name]['rows']} dates")
    mf.write_text(json.dumps(manifest, indent=2))


def load_releases(name: str) -> pd.DataFrame:
    """Release dates for 'cpi' or 'empsit', one row per date."""
    d = json.loads((MACRO / f"fred_{name}_release_dates.json").read_text())["release_dates"]
    return pd.DataFrame({"event_date": pd.to_datetime([r["date"] for r in d])})


def headline(name: str) -> pd.DataFrame:
    """One headline release per month. FRED also lists non-headline events under the same
    release: CPI's annual seasonal-factor revision (every February, two days before the January
    CPI), and payrolls' annual and benchmark revisions (always after the Friday headline).
    So CPI keeps the latest date in a month and payrolls the earliest. Months with no release
    (the 2013 and 2025 shutdowns) simply have no row."""
    r = load_releases(name).sort_values("event_date")
    keep = "last" if name == "cpi" else "first"
    month = r.event_date.dt.to_period("M")
    return r[~month.duplicated(keep=keep)].reset_index(drop=True)


def pull() -> None:
    pull_fred()
    FOMC.mkdir(parents=True, exist_ok=True)
    mf = FOMC / "MANIFEST.json"
    manifest = json.loads(mf.read_text()) if mf.exists() else {}
    jobs = [(f"fomchistorical{y}.htm", BASE + f"fomchistorical{y}.htm") for y in HIST_YEARS]
    jobs.append(("fomccalendars.htm", BASE + "fomccalendars.htm"))
    for name, url in jobs:
        path = FOMC / name
        if path.exists():
            continue
        _curl(url, path)
        manifest[name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "bytes": path.stat().st_size}
        print(f"{name}: {path.stat().st_size / 1e3:.0f} KB")
    mf.write_text(json.dumps(manifest, indent=2))


def _hist(year: int) -> list[dict]:
    html = (FOMC / f"fomchistorical{year}.htm").read_text()
    rows = []
    for h in re.findall(r"<h5[^>]*>(.*?)</h5>", html):
        h = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", h)).strip()
        if not re.search(r"\d{4}$", h):
            continue  # not a meeting heading
        # "July 31-August 1", "Jan/Feb 31-1" (cross-month: the meeting ends in the last month
        # named), or a single day
        m = re.match(r"([A-Za-z]+(?:/[A-Za-z]+)?) (\d+)(?:-(?:([A-Za-z]+) )?(\d+))? ?(.*?) - (\d{4})$", h)
        if not m:
            raise ValueError(f"unparsed FOMC heading in {year}: {h!r}")
        m1, d1, m2, d2, rest, y = m.groups()
        end = pd.Timestamp(int(y), MON[(m2 or m1).split("/")[-1]], int(d2 or d1))
        rows.append({"event_date": end, "scheduled":
                     not re.search(r"unscheduled|Conference Call|notation vote", rest),
                     "kind": rest, "source": f"fomchistorical{year}"})
    return rows


def _calendar() -> list[dict]:
    html = (FOMC / "fomccalendars.htm").read_text()
    rows = []
    for yr, block in re.findall(r"(\d{4}) FOMC Meetings</a></h4>(.*?)(?=\d{4} FOMC Meetings</a>|$)",
                                html, flags=re.S):
        for mon, dates in re.findall(
                r'fomc-meeting__month[^>]*><strong>(.*?)</strong></div>\s*<div[^>]*fomc-meeting__date[^>]*>(.*?)</div>',
                block, flags=re.S):
            mon = re.sub(r"<[^>]+>", "", mon).strip()
            dates = re.sub(r"<[^>]+>|\*", "", dates).strip()
            m = re.match(r"([\d-]+)\s*(.*)$", dates)
            if not m:
                continue
            span, note = m.groups()
            months = [MON[x.strip()] for x in mon.split("/")]
            d_last = int(span.split("-")[-1])
            month = months[-1]  # cross-month meetings list "Apr/May" and "30-1"
            rows.append({"event_date": pd.Timestamp(int(yr), month, d_last), "scheduled":
                         not re.search(r"unscheduled|Conference Call|notation vote", note),
                         "kind": note or "Meeting", "source": "fomccalendars"})
    return rows


def load_fomc() -> pd.DataFrame:
    rows = [r for y in HIST_YEARS for r in _hist(y)] + [r for r in _calendar()
                                                          if r["event_date"].year >= 2021]
    return pd.DataFrame(rows).sort_values("event_date").reset_index(drop=True)


def check() -> None:
    df = load_fomc()
    df["year"] = df.event_date.dt.year
    print(f"FOMC events {len(df)}, {df.event_date.min().date()} to {df.event_date.max().date()}")
    print("scheduled per year:", df[df.scheduled].groupby("year").size().to_dict())
    print("unscheduled events:", [(str(d.date()), k) for d, k, s in
                                  zip(df.event_date, df.kind, df.scheduled) if not s])
    print("duplicate dates:", int(df.event_date.duplicated().sum()))
    print("weekend event dates:", [str(d.date()) for d in df.event_date if d.dayofweek >= 5])
    for name in FRED_RELEASES:
        r = headline(name)
        r = r[(r.event_date >= "2010-01-01") & (r.event_date < "2026-10-01")]
        months = pd.period_range("2010-01", "2026-09", freq="M")
        absent = [str(m) for m in months if m not in set(r.event_date.dt.to_period("M"))]
        print(f"{name}: {len(r)} headline dates 2010-01 to 2026-09; months with none: {absent}"
              f" | weekend: {int((r.event_date.dt.dayofweek >= 5).sum())}")


if __name__ == "__main__":
    {"pull": pull, "check": check}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
