"""
Databento XCBF.PITCH coverage and cost probe for vix_roll_carry (workflow 2.2). Free metadata
calls only: nothing is downloaded or billed, and no prices are seen.

    python -m research.killed.vix_roll_carry.databento_probe

Reports the dataset range, available schemas, and the billable size and cost of each candidate
pull: VX daily bars from 2018-11 (source parity, check 6) and VXM daily bars, BBO and
definitions from 2020-08 (cost model, D6). The key is read as in
research/killed/stress_residual_reversal/databento_scope.py and never printed.
"""

from __future__ import annotations

from datetime import date

from research.killed.stress_residual_reversal.databento_scope import _client

DATASET = "XCBF.PITCH"

PULLS = [
    # (label, parent symbol, schema, start)
    ("VX daily bars (parity)", "VX.FUT", "ohlcv-1d", "2018-11-04"),
    ("VX statistics (settles)", "VX.FUT", "statistics", "2018-11-04"),
    ("VX definitions", "VX.FUT", "definition", "2018-11-04"),
    ("VXM daily bars", "VXM.FUT", "ohlcv-1d", "2020-08-01"),
    ("VXM statistics (settles)", "VXM.FUT", "statistics", "2020-08-01"),
    ("VXM definitions", "VXM.FUT", "definition", "2020-08-01"),
    ("VXM BBO 1-minute (cost model)", "VXM.FUT", "bbo-1m", "2020-08-01"),
    ("VXM top-of-book changes (cost model)", "VXM.FUT", "tbbo", "2020-08-01"),
]


def main() -> None:
    c = _client()
    datasets = c.metadata.list_datasets()
    if DATASET not in datasets:
        raise SystemExit(f"{DATASET} not available to this key; datasets: {datasets}")
    rng = c.metadata.get_dataset_range(DATASET)
    print("dataset range:", rng)
    schemas = c.metadata.list_schemas(DATASET)
    print("schemas:", schemas)

    end = rng["end"] if isinstance(rng, dict) else str(date.today())
    for label, sym, schema, start in PULLS:
        if schema not in schemas:
            print(f"{label}: schema {schema} not offered")
            continue
        kw = dict(dataset=DATASET, symbols=[sym], stype_in="parent", schema=schema,
                  start=start, end=end)
        try:
            size = c.metadata.get_billable_size(**kw)
            cost = c.metadata.get_cost(**kw)
            records = c.metadata.get_record_count(**kw)
            print(f"{label}: {records:,} records, {size / 1e6:,.1f} MB, ${cost:,.2f}")
        except Exception as e:
            print(f"{label}: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
