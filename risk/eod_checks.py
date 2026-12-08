"""
eod_checks.py

End-of-day invariant checks. Once daily,
after session close, this audits that the engine's bookkeeping and the
broker's own state agree with what a canary's fixed EOD contract (flat by
close) and its own signal ledger say should have happened.

This is a read-only audit: it never places an order or mutates broker state,
and a failure only alerts (kind `eod_invariants`) -- it does not trip the kill
switch. Position-reconciliation divergence is a *different*, already-covered
invariant (run_live.py::run_daily_reconciliation) that does trip it; the
checks here catch a narrower, EOD-specific set of bookkeeping problems
(stuck orders, fill-count drift, orphaned ledger links, a missed schedule) the
daily reconciliation's single broker-vs-recorded-position comparison can't see
on its own.

Every check function takes the shared `EodCheckResult` and appends a message
via `.fail()` rather than raising or returning a bool, so `run_eod_checks` can
run every check regardless of an earlier one's outcome and the caller gets one
consolidated report, not just the first failure (unlike RiskGate's pre-trade
checks, where failing fast on the first rejection is the right call for a
single order -- an end-of-day audit wants the full picture).

Orchestration that requires a live IBKR connection (resyncing open
orders/executions, refetching the day's bars) lives in run_live.py, not here
-- everything in this module is pure DB reads, so it is hermetically testable
without TWS (see tests/test_eod_checks.py).
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field

from database import market_data as _mdb
from database import trading as _tdb
from market_data.bar_feed import BAR_SECONDS
from utils import market_calendar

# The one strategy whose action count has a fixed, calendar-derived schedule
# to check against; the other canary
# (canary_zrevert) is data-driven and has no such fixed expectation to check.
METRONOME_STRATEGY_NAME = "canary_metronome"
METRONOME_CYCLE_PHASE = "cycle"


@dataclass
class EodCheckResult:
    instance: str
    symbol: str
    trading_date: datetime.date
    failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    def fail(self, message: str) -> None:
        self.failures.append(message)


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def check_flat_at_eod(result: EodCheckResult, symbol: str, broker_position: float,
                      expected_position: float = 0.0) -> None:
    """Broker-reported position matches the strategy's expected EOD position
    (0 for both canaries -- both flatten at their own EOD check, see
    strategy/canary/canary_metronome.py and canary_zrevert.py)."""
    if broker_position != expected_position:
        result.fail(
            f"{symbol}: broker position {broker_position} != expected EOD "
            f"position {expected_position}"
        )


def check_no_open_orders(result: EodCheckResult, client_id: int) -> None:
    """Zero non-terminal orders remain open for this instance's orders client."""
    open_orders = _tdb.get_open_orders(client_id)
    if open_orders:
        ids = ", ".join(str(o["id"]) for o in open_orders)
        result.fail(f"{len(open_orders)} non-terminal order(s) still open: ids [{ids}]")


def check_filled_quantity_matches_executions(result: EodCheckResult, client_id: int,
                                             trading_date: datetime.date) -> None:
    """Every order's filled_quantity matches the sum of its own executions' shares."""
    mismatches = _tdb.get_order_fill_mismatches(client_id, trading_date.isoformat())
    for m in mismatches:
        result.fail(
            f"order {m['id']} ({m['symbol']}): filled_quantity={m['filled_quantity']} "
            f"!= summed executions={m['summed_shares']}"
        )


def check_signal_order_links(result: EodCheckResult, instance: str,
                             trading_date: datetime.date) -> None:
    """Every strategy_signals row with a real order_id links to an order that
    actually exists (no orphans)."""
    orphans = _tdb.get_orphaned_signal_links(instance, trading_date.isoformat())
    for row in orphans:
        result.fail(f"signal {row['id']} references missing order id {row['order_id']}")


def expected_metronome_action_count(d: datetime.date) -> int:
    """Number of canary_metronome's 30-min action points actually reached on
    `d` before that day's flatten time -- fewer than the full 12 on a known
    early-close day, since the strategy's flatten check runs ahead of its
    action-point check on every bar (strategy/canary/canary_metronome.py's
    module docstring) and nothing after it is ever considered."""
    flatten_at = market_calendar.flatten_time(d)
    return sum(1 for t in market_calendar.action_points() if t < flatten_at)


def check_metronome_action_count(result: EodCheckResult, instance: str, symbol: str,
                                 trading_date: datetime.date) -> None:
    """canary_metronome-specific: the number of bars where the strategy
    reached a cycle action point (decision_state.phase == "cycle") matches
    the day's expected schedule -- catches a missed bar, a stalled cursor, or
    a restart landing mid-cycle differently than expected."""
    signals = _tdb.get_signals_for_date(instance, symbol, trading_date.isoformat())
    actual = 0
    for row in signals:
        if not row["decision_state"]:
            continue
        try:
            phase = json.loads(row["decision_state"]).get("phase")
        except (TypeError, ValueError, AttributeError):
            continue
        if phase == METRONOME_CYCLE_PHASE:
            actual += 1

    expected = expected_metronome_action_count(trading_date)
    if actual != expected:
        result.fail(
            f"canary_metronome action count {actual} != expected {expected} "
            f"for {trading_date.isoformat()}"
        )


def check_bar_count(result: EodCheckResult, symbol: str, bar_size: str,
                    trading_date: datetime.date, what_to_show: str = "TRADES") -> None:
    """Processed (cached) bar count for the day matches the session's
    expected bar count for this bar_size -- catches a gap in the intraday
    feed (a missed poll, a stale BarFeed cursor)."""
    bar_seconds = BAR_SECONDS[bar_size]
    expected = market_calendar.expected_bar_count(trading_date, bar_seconds)
    actual = _mdb.count_bars_for_date(
        symbol, bar_size, trading_date.isoformat(), what_to_show=what_to_show,
    )
    if actual != expected:
        result.fail(
            f"processed bar count {actual} != expected {expected} "
            f"for {trading_date.isoformat()} ({bar_size})"
        )


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def run_eod_checks(
    *,
    instance: str,
    strategy_name: str,
    symbol: str,
    client_id: int,
    broker_position: float,
    bar_size: str,
    expected_eod_position: float = 0.0,
    what_to_show: str = "TRADES",
    trading_date: datetime.date | None = None,
    today_fn=datetime.date.today,
) -> EodCheckResult:
    """Run every check above and return the consolidated result.

    Pure/hermetic: `broker_position` is caller-supplied (from a live broker
    callback, already resynced -- see run_live.py::run_eod_invariant_checks),
    everything else reads the DB. The metronome-specific action-count check
    only runs when `strategy_name == METRONOME_STRATEGY_NAME`; the bar-count
    check only runs when `bar_size` is one BarFeed actually tracks a cursor
    for (a daily-bar instance has no intraday session to count bars against).
    """
    trading_date = trading_date or today_fn()
    result = EodCheckResult(instance=instance, symbol=symbol, trading_date=trading_date)

    check_flat_at_eod(result, symbol, broker_position, expected_eod_position)
    check_no_open_orders(result, client_id)
    check_filled_quantity_matches_executions(result, client_id, trading_date)
    check_signal_order_links(result, instance, trading_date)

    if strategy_name == METRONOME_STRATEGY_NAME:
        check_metronome_action_count(result, instance, symbol, trading_date)

    if bar_size in BAR_SECONDS:
        check_bar_count(result, symbol, bar_size, trading_date, what_to_show)

    return result


def format_alert_message(result: EodCheckResult) -> str:
    """One consolidated message for every failure in `result` -- a single
    Discord alert per run, not one per failing check."""
    header = f"{result.instance} ({result.symbol}) EOD checks for {result.trading_date.isoformat()}"
    if result.ok:
        return f"{header}: all invariants OK"
    body = "; ".join(result.failures)
    return f"{header}: {len(result.failures)} failure(s) -- {body}"
