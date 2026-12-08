"""
Stage-2 ZN pull for treasury_auction_cycle (workflow 1.4, 2.2). Billed, so it re-reads the exact
cost first and refuses above MAX_COST_USD. No returns are computed and no prices are printed.

    python -m research.killed.treasury_auction_cycle.databento_pull

Raw .dbn.zst files go under data/raw/databento/zn/ with a sha256 manifest; a file already on
disk is never re-downloaded.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pandas as pd

from research.killed.treasury_auction_cycle.databento_probe import DATASET, PULLS, START
from research.killed.stress_residual_reversal.databento_scope import _client

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "raw" / "databento" / "zn"
MANIFEST = OUT / "MANIFEST.json"
MAX_COST_USD = 1.0


def _retry(fn, tries: int):
    """Databento's historical host times out intermittently on the heavy schemas."""
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(10 * 2 ** i)


def _jobs(ends: dict[str, str]):
    """(schema, label, start, end, filename). Daily bars are one small file; the heavy schemas
    go a year at a time so one read timeout loses a year, not the whole history."""
    for _, schema in PULLS:
        end = pd.Timestamp(ends[schema])
        if schema == "ohlcv-1d":
            yield schema, START, end.isoformat(), f"ZN_{schema}.dbn.zst"
            continue
        for y in range(2010, end.year + 1):
            a = max(pd.Timestamp(START, tz="UTC"), pd.Timestamp(f"{y}-01-01", tz="UTC"))
            b = min(end, pd.Timestamp(f"{y + 1}-01-01", tz="UTC"))
            yield schema, a.isoformat(), b.isoformat(), f"ZN_{schema}_{y}.dbn.zst"


def main() -> None:
    c = _client()
    rng = c.metadata.get_dataset_range(DATASET)
    ends = {k: v["end"] for k, v in rng["schema"].items()}
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    failed = []
    for schema, start, end, name in _jobs(ends):
        path = OUT / name
        if path.exists():
            manifest.setdefault(name, {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                       "bytes": path.stat().st_size, "schema": schema})
            continue
        kw = dict(dataset=DATASET, symbols=["ZN.FUT"], stype_in="parent", schema=schema,
                  start=start, end=end)
        try:
            cost = _retry(lambda: c.metadata.get_cost(**kw), tries=4)
        except Exception as e:
            failed.append(name)
            print(f"{name}: cost check FAILED {type(e).__name__}", flush=True)
            continue
        if cost > MAX_COST_USD:
            raise SystemExit(f"{name}: ${cost:.2f} exceeds cap ${MAX_COST_USD:.2f}")
        part = path.with_suffix(".part")
        try:
            def fetch():
                part.unlink(missing_ok=True)  # get_range refuses to overwrite a failed attempt
                c.timeseries.get_range(**kw, path=part)

            _retry(fetch, tries=3)
        except Exception as e:  # a partial file must never look complete
            part.unlink(missing_ok=True)
            failed.append(name)
            print(f"{name}: FAILED {type(e).__name__}", flush=True)
            continue
        part.rename(path)
        manifest[name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "bytes": path.stat().st_size, "schema": schema, "start": start,
                          "end": end, "cost_usd": round(cost, 4)}
        MANIFEST.write_text(json.dumps(manifest, indent=2))
        print(f"{name}: ${cost:.3f}, {path.stat().st_size / 1e6:.1f} MB", flush=True)
    MANIFEST.write_text(json.dumps(manifest, indent=2))
    if failed:
        raise SystemExit(f"{len(failed)} chunk(s) failed, rerun to retry: {failed}")


if __name__ == "__main__":
    main()
