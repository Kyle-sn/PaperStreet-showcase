"""
parity.py

Nightly parity/oracle job. Once a
canary's trading day is complete, this replays that day's *cached* bars
through the backtest engine (DB-only -- no TWS, no Gateway needed) and diffs
the replay against what the live loop actually recorded in `strategy_signals`
that day. A clean diff is the desired steady state, run for every canary
instance on a schedule (`deploy/vm/systemd/paperstreet-parity.timer`, 15:45 CT
-- after both the 15:50 ET flatten and the 16:05 ET EOD invariant check, and
after `paperstreet-trading-stop.timer` has brought the engines down for the
day, so the replay reads a stable, non-racing DB).

The comparison surface is `strategy_signals`, not `orders` --
`orders` is post-gate/post-dedup and cannot represent a no-op bar, which this
job needs to see as much as an emitted order.

Comparison philosophy
----------------------
Both canaries' target functions are deterministic given their own internal
counters and the *injected position* -- never "whether the live fill
actually happened," just the fill's resulting quantity feeding the next
bar's decision. So on a bar where the live and simulated position genuinely
agree, decision_state and the emitted order *must* match if there is no bug;
an empty diff there is a real "no bugs" signal, not a coincidence. A bar
where they disagree (a cancelled passive LMT, SimBroker's one-bar LMT
expiry, the DAY-probe fill, or simply an operator's manual intervention) is
an *expected* divergence source with nothing to compare against -- it is
reported informationally, never counted as a failure.

Alignment: both canaries emit at most one `OrderRequest` per bar (`on_bar`,
not `on_bars` -- see strategy/canary/*.py), so the live ledger has exactly
one `strategy_signals` row per session bar on a healthy day, in the same
chronological order the backtest replay produces them. Pairing live ledger
rows with simulated bars by *position* (not by parsing/matching a shared
timestamp key) is therefore a correctness-preserving simplification specific
to these two single-order-per-bar strategies -- a future multi-order-per-bar
strategy would need bar_end-keyed matching instead.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
from dataclasses import dataclass, field

import pandas as pd

from backtesting.config import BacktestConfig
from backtesting.runner import run_backtest
from database import market_data as _mdb
from database import trading as _tdb
from market_data.bar_feed import BAR_SECONDS
from utils import market_calendar
from utils.engine_config import load_all_configs
from utils.log_config import setup_logger

logger = setup_logger(__name__)

STRICT_MODE = "strict"

# Share-count tolerance for "does the live ledger's recorded position agree
# with the simulated position." Both are plain share counts, so this is
# really just protecting against float round-trip noise, not a real slack.
POSITION_TOL = 1e-6
FLOAT_REL_TOL = 1e-9
FLOAT_ABS_TOL = 1e-9

# How many calendar days of trailing cache to pull for strategy warm-up ahead
# of the trading date (covers a long weekend; weekends/holidays simply have
# no cached bars and are skipped by the underlying DataFrame filter).
WARMUP_LOOKBACK_DAYS = 7


@dataclass
class BarDiff:
    """One disagreement found on a specific bar (by position in the day's
    sequence; -1 for a whole-day-level diff such as a row-count mismatch)."""
    index: int
    kind: str  # "bar_count" | "decision_state" | "order"
    detail: str


@dataclass
class ParityResult:
    instance: str
    symbol: str
    trading_date: datetime.date
    parity_mode: str | None = None
    skipped: bool = False
    skip_reason: str | None = None
    expected_bars: int = 0
    actual_bars: int = 0
    diffs: list[BarDiff] = field(default_factory=list)
    # Bars where live and sim position disagreed -- not diffed, reported only
    # for a human to sanity-check (see module docstring).
    diverged_bars: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True if there is nothing to alert on: either the day was skipped
        (incomplete data -- never diffed) or every comparable bar matched."""
        return self.skipped or not self.diffs


# ---------------------------------------------------------------------------
# Pure comparison helpers
# ---------------------------------------------------------------------------

def _values_match(a, b) -> bool:
    """Leaf-level equality for one decision_state value: numeric with a
    float tolerance (both sides replay identical arithmetic on identical
    cached bars, so exact equality would be expected in principle, but a
    tight tolerance is safer against floating-point order-of-operations
    differences), everything else exact."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=FLOAT_REL_TOL, abs_tol=FLOAT_ABS_TOL)
    if isinstance(a, dict) and isinstance(b, dict):
        return decision_states_match(a, b)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_values_match(x, y) for x, y in zip(a, b))
    return a == b


def decision_states_match(live: dict, sim: dict) -> bool:
    """True if two decision_state snapshots agree -- same keys, and every
    value matches per `_values_match` above."""
    return live.keys() == sim.keys() and all(_values_match(live[k], sim[k]) for k in live)


def _parse_decision_state(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {}


def _session_open_utc(d: datetime.date) -> pd.Timestamp:
    """That day's session-open instant (09:30 ET) as a UTC Timestamp --
    matches the tz-aware UTC bar timestamps the intraday `formatDate=2` storage
    produces, so it compares cleanly against a loaded bar's `datetime`."""
    naive = datetime.datetime.combine(d, market_calendar.SESSION_OPEN)
    return pd.Timestamp(naive, tz="America/New_York").tz_convert("UTC")


# ---------------------------------------------------------------------------
# Per-instance replay + diff
# ---------------------------------------------------------------------------

def run_instance_parity(config, trading_date: datetime.date) -> ParityResult:
    """Replay one canary instance's `trading_date` from the DB and diff it
    against that day's `strategy_signals` ledger. Pure/hermetic: everything
    here is DB reads plus an in-process backtest replay, no TWS connection
    """
    symbol = config.symbols[0]
    bar_size = config.bar_size
    result = ParityResult(
        instance=config.instance, symbol=symbol, trading_date=trading_date,
        parity_mode=config.parity_mode,
    )

    if bar_size not in BAR_SECONDS:
        result.skipped = True
        result.skip_reason = f"bar_size {bar_size!r} has no intraday session to replay"
        return result

    bar_seconds = BAR_SECONDS[bar_size]
    result.expected_bars = market_calendar.expected_bar_count(trading_date, bar_seconds)
    result.actual_bars = _mdb.count_bars_for_date(
        symbol, bar_size, trading_date.isoformat(), what_to_show=config.what_to_show,
    )
    if result.actual_bars < result.expected_bars:
        result.skipped = True
        result.skip_reason = (
            f"cached bar count {result.actual_bars} short of expected "
            f"{result.expected_bars} -- never diff against incomplete data"
        )
        return result

    live_rows = _tdb.get_signals_for_date(config.instance, symbol, trading_date.isoformat())

    sim_records: list[dict] = []

    def hook(bar, position_in, orders, decision_state):
        sim_records.append({
            "position_in": position_in, "orders": orders, "decision_state": decision_state,
        })

    trade_start = _session_open_utc(trading_date)
    bt_config = BacktestConfig(
        strategy_name=config.strategy, symbol=symbol, strategy_params=config.params,
        bar_size=bar_size, what_to_show=config.what_to_show, data_source="db",
        start=(trading_date - datetime.timedelta(days=WARMUP_LOOKBACK_DAYS)).isoformat(),
        end=(trading_date + datetime.timedelta(days=1)).isoformat(),
        fill="next_open",
    )
    run_backtest(bt_config, signal_hook=hook, trade_start=trade_start)

    if len(sim_records) != len(live_rows):
        result.diffs.append(BarDiff(
            index=-1, kind="bar_count",
            detail=f"sim replay produced {len(sim_records)} bar(s) of decisions, "
                   f"live ledger has {len(live_rows)}",
        ))

    for i, (live_row, sim) in enumerate(zip(live_rows, sim_records)):
        live_state = _parse_decision_state(live_row["decision_state"])
        sim_state = sim["decision_state"] or {}

        live_position = live_state.get("position")
        positions_agree = (
            live_position is not None
            and math.isclose(float(live_position), float(sim["position_in"]), abs_tol=POSITION_TOL)
        )
        if not positions_agree:
            result.diverged_bars.append(i)
            continue

        if not decision_states_match(live_state, sim_state):
            result.diffs.append(BarDiff(
                i, "decision_state", f"live={live_state} sim={sim_state}",
            ))

        live_order = (live_row["action"], live_row["quantity"]) if live_row["action"] else None
        sim_orders = [(o.action, o.quantity) for o in sim["orders"]]
        sim_order = sim_orders[0] if sim_orders else None
        if live_order != sim_order:
            result.diffs.append(BarDiff(
                i, "order", f"live={live_order} sim={sim_order}",
            ))

    return result


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def run_parity_job(trading_date: datetime.date | None = None, config_dir=None) -> list[ParityResult]:
    """Run `run_instance_parity` for every enabled canary (`harness=True`)
    instance. Non-harness instances have nothing to diff against (no fixed
    expectation, no parity contract) and are skipped entirely -- not even a
    ParityResult is produced for them."""
    trading_date = trading_date or datetime.date.today()
    configs = [c for c in load_all_configs(config_dir) if c.is_harness and c.enabled]
    return [run_instance_parity(c, trading_date) for c in configs]


def format_alert_message(results: list[ParityResult], trading_date: datetime.date) -> str:
    """One consolidated message covering every instance's result -- same
    one-alert-per-run shape as risk/eod_checks.py::format_alert_message."""
    header = f"Canary parity check for {trading_date.isoformat()}"
    failing = [r for r in results if not r.ok]
    if not failing:
        skipped = [r for r in results if r.skipped]
        if skipped:
            names = ", ".join(f"{r.instance} ({r.skip_reason})" for r in skipped)
            return f"{header}: no diffs (skipped: {names})"
        return f"{header}: all instance(s) clean"

    parts = []
    for r in failing:
        detail = "; ".join(f"{d.kind}@{d.index}: {d.detail}" for d in r.diffs)
        parts.append(f"{r.instance}: {len(r.diffs)} diff(s) -- {detail}")
    return f"{header}: {'; '.join(parts)}"


def main():
    from alerts import send_alert

    parser = argparse.ArgumentParser(description="Nightly canary parity/oracle job")
    parser.add_argument("--date", help="Trading date to replay (YYYY-MM-DD); default today")
    args = parser.parse_args()
    trading_date = datetime.date.fromisoformat(args.date) if args.date else datetime.date.today()

    results = run_parity_job(trading_date)
    if not results:
        logger.info("Parity job: no enabled canary instances configured; nothing to do")
        return

    message = format_alert_message(results, trading_date)
    strict_failures = [r for r in results if not r.ok and r.parity_mode == STRICT_MODE]
    if strict_failures:
        logger.error(message)
        send_alert("parity_diff", message, min_interval_s=0)
    else:
        logger.info(message)


if __name__ == "__main__":
    main()
