"""
Databento GLBX.MDP3 coverage and cost probe for treasury_auction_cycle (workflow 1.4, 2.2).
Free metadata calls only: nothing is downloaded or billed, and no prices are seen.

    python -m research.killed.treasury_auction_cycle.databento_probe

Prices the ZN daily pulls the workflow needs: ohlcv-1d for the outright futures, statistics
(settlement prices) and definitions (expiry, first-notice-relevant metadata).
"""

from __future__ import annotations

from research.killed.stress_residual_reversal.databento_scope import _client

DATASET = "GLBX.MDP3"
START = "2010-06-06"

PULLS = [
    # (label, schema)
    ("ZN daily bars", "ohlcv-1d"),
    ("ZN statistics (settles)", "statistics"),
    ("ZN definitions", "definition"),
]


def main() -> None:
    c = _client()
    rng = c.metadata.get_dataset_range(DATASET)
    print("dataset range:", rng)
    ends = {k: v["end"] for k, v in rng["schema"].items()}
    total = 0.0
    for label, schema in PULLS:
        kw = dict(dataset=DATASET, symbols=["ZN.FUT"], stype_in="parent", schema=schema,
                  start=START, end=ends[schema])
        cost = c.metadata.get_cost(**kw)
        size = c.metadata.get_billable_size(**kw)
        total += cost
        print(f"{label}: ${cost:.2f}, {size / 1e6:.1f} MB")
    print(f"total: ${total:.2f}")


if __name__ == "__main__":
    main()
