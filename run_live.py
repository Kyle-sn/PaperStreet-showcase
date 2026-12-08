import argparse
import datetime
import json
import logging
import os
import sys
import time

import pandas as pd

from alerts import send_alert
from contracts.contract_handler import ContractHandler
from database import initialize_db
from database import market_data as _mdb
from database import trading as _tdb
from market_data.bar_feed import BAR_SECONDS, BarFeed
from orders import order_types
from orders.order_handler import (
    cancel_due_orders,
    connect_orders_handler,
    place_order,
    reconcile_open_orders,
    request_executions,
    request_open_orders,
)
from research.session import Session
from risk import eod_checks
from risk.account_state import AccountState
from risk.gate import RiskConfig, build_risk_gate
from risk.latch_store import DbLatchStore
from risk.reconciliation import reconcile_position
from strategy.registry import build_strategy
from utils import market_calendar
from utils.connection_constants import ACCOUNT_NUMBER
from utils.engine_config import ConfigError, StrategyConfig, load_all_configs, validate_configs
from utils.log_config import setup_logger

logger = setup_logger(__name__)

# Every strategy instance is selected by --instance at the command line and
# configured entirely from its config/strategies/<instance>.toml file (see
# utils/engine_config.py). There is no in-code default strategy/symbol --
# swapping or adding a strategy
# is a config change, not a code change.

# Matches systemd's RestartPreventExitStatus so a bad config or a refused
# paper guard doesn't crash-loop.
CONFIG_EXIT_CODE = 78

# Backoff schedule (seconds) for reconnect attempts; holds at the last value.
RECONNECT_BACKOFF_SECONDS = [5, 10, 30, 60]


def load_instance_config(instance: str, config_dir=None) -> StrategyConfig:
    """Load this instance's config, validating it against every config in
    the directory (not just this one) so a collision introduced by a
    sibling config is caught before this process starts trading.

    Raises ConfigError (fatal -- caller alerts and exit(78)) if the instance
    is missing, disabled, multi-symbol (live driving is single-symbol; see
    docs/ROADMAP.md Backlog), or requests a bar_size that is neither "1 day"
    nor one of BarFeed's supported intraday sizes.
    """
    configs = load_all_configs(config_dir)
    validate_configs(configs)
    matches = [c for c in configs if c.instance == instance]
    if not matches:
        raise ConfigError(f"No config found for instance {instance!r}")
    config = matches[0]
    if not config.enabled:
        raise ConfigError(f"Instance {instance!r} is disabled (enabled = false)")
    if len(config.symbols) != 1:
        raise ConfigError(
            f"Instance {instance!r}: multi-symbol live driving is not supported yet "
            f"(got {config.symbols})"
        )
    if config.bar_size != "1 day" and config.bar_size not in BAR_SECONDS:
        raise ConfigError(
            f"Instance {instance!r}: unsupported bar_size {config.bar_size!r} "
            f"(supported: '1 day', {sorted(BAR_SECONDS)})"
        )
    return config


def enforce_paper_guard(config: StrategyConfig, account_ids: list[str]) -> None:
    """Canary-only guard: refuse to run a canary_* instance against anything but a confirmed paper
    account. Non-canary instances are unaffected. Called after the session
    connects (account_ids is only populated once managedAccounts() fires).

    Raises ConfigError on refusal; caller alerts and exit(78). Re-checks
    paper_only here even though validate_configs already requires it on
    canary instances -- a config edited after that check (or a bug in it)
    should never let a canary trade a live account.
    """
    if not config.is_harness:
        return
    if not config.paper_only:
        raise ConfigError(f"{config.instance}: canary instance must set paper_only = true")
    if ACCOUNT_NUMBER not in account_ids or not ACCOUNT_NUMBER.startswith("DU"):
        raise ConfigError(
            f"{config.instance}: paper guard refused -- account {ACCOUNT_NUMBER!r} not "
            f"confirmed paper (reported account ids: {account_ids})"
        )


def get_latest_bar(session, symbol: str, what_to_show: str = "TRADES"):
    df = session.market_data.get_daily_bars(symbol, what_to_show=what_to_show)
    bar = df.iloc[-1].to_dict()
    # The DataFrame carries the bar's timestamp as its index, not a column, so
    # to_dict() alone drops it — restore it explicitly. Strategies and the
    # signal ledger both expect a "datetime" key on every bar dict
    # (docs/DATA_MODEL.md).
    bar["datetime"] = df.index[-1]
    return bar


def _has_working_order(order_app, symbol: str, strategy_name: str, client_id: int) -> bool:
    """Working-order guard: true if a non-terminal, blocking order for this
    (symbol, strategy, client) already exists, checked against both the DB and
    this connection's in-memory view of IBKR's own open orders (populated by
    reqOpenOrders() at startup/reconnect) -- belt-and-suspenders against a
    dropped DB write ever leaving a duplicate-order gap. IBKR's view has no
    notion of "blocking"/terminal-vs-not beyond status, so it's filtered the
    same way the DB query is.
    """
    if _tdb.has_open_blocking_order(symbol, strategy_name, client_id):
        return True
    return any(
        o["symbol"] == symbol and o.get("status") not in _tdb.TERMINAL_ORDER_STATUSES
        for o in order_app.open_orders.values()
    )


def execute_trade(signal, order_app, contract, strategy_name, client_id,
                  risk_gate=None, account_state=None, signal_id=None):
    """Submit one signal, subject to the working-order guard and the
    risk gate. Every non-submission outcome (guard suppression, gate
    rejection, a failed DB save) is recorded on the signal's ledger row via
    `mark_signal_suppressed` rather than silently dropped. Returns the
    `PlacedOrder`
    (orders/order_handler.py), or None if suppressed before `place_order` was
    even called.

    The working-order guard only ever applies to `role="open"` signals.
    `signal.role` and `signal.blocking` are orthogonal (strategy/signal.py):
    role says whether *this* signal may increase exposure or only ever
    reduces it; blocking says whether a *future* same-kind signal should be
    suppressed while this one is still working. A `role="reduce"` signal
    (an EOD flatten, a stop-style exit) must never itself be suppressed by
    an existing working order, regardless of its own `blocking` value --
    otherwise a strategy with `blocking=True` (BaseStrategy.sell()/buy()'s
    default, including on a flatten) would have its own flatten silently
    dropped by a still-open passive order it was trying to get out from
    under.
    """
    if (signal.role == "open" and signal.blocking
            and _has_working_order(order_app, signal.symbol, strategy_name, client_id)):
        logger.info(
            f"Suppressing {signal.action} signal for {signal.symbol}: "
            f"a blocking order is already working"
        )
        if signal_id is not None:
            _tdb.mark_signal_suppressed(signal_id, "blocking_order_open")
        return None

    order = order_types.order_from_request(signal)
    # Pass the strategy name so the order is grouped into the right logical trade
    # (orders.trade_group_id / trades table).
    result = place_order(
        order_app, contract, order, strategy_name=strategy_name,
        risk_gate=risk_gate, account_state=account_state,
        role=signal.role, blocking=signal.blocking,
        cancel_after_s=signal.cancel_after_s, signal_id=signal_id,
    )

    if result.status == "rejected":
        logger.warning(f"{signal.action} signal not placed (risk gate rejected)")
        if signal_id is not None:
            _tdb.mark_signal_suppressed(signal_id, "risk_gate_rejected")
    elif result.status == "db_failed":
        if signal_id is not None:
            _tdb.mark_signal_suppressed(signal_id, "order_db_save_failed")
    elif signal_id is not None and result.db_id is not None:
        _tdb.mark_signal_executed(signal_id, result.db_id)

    return result


def process_bar(strategy, bar, session, order_app, contract, risk_gate, symbol,
                instance, client_id, strategy_name):
    """Process one completed bar end-to-end: signal generation, the
    signal ledger (one row per emitted signal, or one no-op row when nothing
    was emitted), and execution.

    `bar` may carry a "bar_end" key (intraday bars, from BarFeed) -- it is
    stripped before the bar reaches the strategy (whose contract is just
    datetime/open/high/low/close/volume, docs/DATA_MODEL.md) but retained for
    the ledger row. Daily bars (no "bar_end") ledger with bar_end=NULL.
    """
    bar_end = bar.get("bar_end")
    strategy_bar = {k: v for k, v in bar.items() if k != "bar_end"}

    position = session.get_position(symbol)
    account_state = AccountState.from_session(session)
    signals = strategy.on_bars({symbol: strategy_bar}, {symbol: position}) or []
    logger.info(f"Bar processed|position={position}|signals={signals}")

    decision_state = json.dumps(strategy.decision_state(), default=str)
    bar_datetime = str(strategy_bar.get("datetime")) if strategy_bar.get("datetime") is not None else None
    bar_close = strategy_bar.get("close")
    bar_end_str = str(bar_end) if bar_end is not None else None

    if not signals:
        _tdb.save_signal(
            strategy_name, symbol, action=None, quantity=None,
            bar_datetime=bar_datetime, bar_close=bar_close,
            instance=instance, client_id=client_id, bar_end=bar_end_str,
            decision_state=decision_state,
        )
        return

    for signal in signals:
        signal_id = _tdb.save_signal(
            strategy_name, signal.symbol, action=signal.action, quantity=signal.quantity,
            bar_datetime=bar_datetime, bar_close=bar_close,
            instance=instance, client_id=client_id, bar_end=bar_end_str,
            decision_state=decision_state,
        )
        execute_trade(signal, order_app, contract, strategy_name, client_id,
                     risk_gate=risk_gate, account_state=account_state, signal_id=signal_id)


def warm_up_strategy(strategy, bar_feed: BarFeed, symbol: str, what_to_show: str = "TRADES"):
    """Replay `strategy.warmup_bars` trailing bars through on_bars (discarding
    every output) before the live loop's real cursor starts, then position
    `bar_feed`'s cursor after the last warm-up bar so the first bar the live
    loop actually acts on is the next one to complete. Reads the DB cache first and tops
    up from IBKR only if the cache is short.

    Always seeds `bar_feed`'s cursor before returning, even when
    `warmup_bars` is 0 (no strategy indicator state to prime) -- a strategy's
    very first-ever start otherwise leaves the cursor at `None`, and the live
    loop's first `get_new_bars()` poll then treats bar_feed's entire
    multi-day trailing window as newly-completed bars, replaying a real
    order for every historical bar since the window start (for
    canary_metronome, which has no indicators and so `warmup_bars=0`, two
    days of 30-min action points, each one capable of placing a real
    order). The `warmup_bars == 0` path seeds the cursor via one real
    `bar_feed.get_new_bars()` poll (discarding the bars it returns) rather
    than a DB cache read, so -- unlike the `warmup_bars > 0` path below --
    it can never be fooled by a stale cache into seeding too far in the past.

    Design constraint (on strategy authors, not enforced here): warm-up only
    reproduces state exactly across a mid-day restart if the strategy's
    indicators are finite-memory (a pure function of the last N bars), not
    exponentially/Wilder-smoothed.
    """
    n = getattr(strategy, "warmup_bars", 0)
    if n <= 0:
        skipped = bar_feed.get_new_bars()
        if skipped:
            logger.info(
                f"No warm-up needed for {symbol}; cursor seeded past "
                f"{len(skipped)} pre-existing completed bar(s), up to {bar_feed.cursor} "
                f"-- the live loop will act on only genuinely new bars from here"
            )
        return

    df = _mdb.get_bars(symbol, bar_size=bar_feed.bar_size, what_to_show=what_to_show)
    if df is None or len(df) < n:
        logger.info(f"Warm-up: cache short for {symbol} ({bar_feed.bar_size}); topping up from IBKR")
        df = bar_feed.market_data.get_intraday_bars(
            symbol, bar_size=bar_feed.bar_size, duration=bar_feed.duration,
            what_to_show=what_to_show,
        )
    if df is None or df.empty:
        logger.warning(f"Warm-up: no bars available for {symbol}; proceeding without warm-up")
        return

    bars = df.tail(n)
    if len(bars) < n:
        logger.warning(
            f"Warm-up: only {len(bars)}/{n} bars available for {symbol}; "
            f"proceeding with what's available"
        )

    span = pd.Timedelta(seconds=bar_feed.bar_seconds)
    last_end = None
    for idx, row in bars.iterrows():
        warm_bar = {
            "datetime": idx, "open": row["open"], "high": row["high"],
            "low": row["low"], "close": row["close"], "volume": row["volume"],
        }
        strategy.on_bars({symbol: warm_bar}, {symbol: 0.0})  # outputs discarded
        last_end = idx + span

    if last_end is not None:
        bar_feed.set_cursor(last_end)
        logger.info(f"Warm-up complete for {symbol}: cursor set to {last_end}")


def alert_persist_failures(failures: list[dict], label: str) -> None:
    """Send one consolidated Discord alert for a batch of DB writes that a
    callback in ib_app.py::_persist dropped since the last drain.

    Split into two alert kinds so an operator can tell "SQLite was
    momentarily busy" (expected under two-process contention, self-heals)
    apart from "a write is actually broken" (needs investigation) at a glance.
    """
    if not failures:
        return
    lock_failures = [f for f in failures if f.get("locked")]
    other_failures = [f for f in failures if not f.get("locked")]
    if lock_failures:
        send_alert("sqlite_busy", f"{label}: {len(lock_failures)} DB write(s) hit lock contention")
    if other_failures:
        kinds = ", ".join(sorted({f["kind"] for f in other_failures}))
        send_alert("db_write_failed", f"{label}: {len(other_failures)} DB write(s) failed (kinds: {kinds})")


def handle_resync_flags(order_app) -> None:
    """Re-request IBKR's own state after a dropped write so the DB self-heals
    (execution upsert is idempotent on ib_exec_id; order status resolves via
    ib_perm_id/ib_order_id -- see ib_app.py::_persist / database/trading.py).
    """
    if order_app.resync_orders:
        order_app.resync_orders = False
        logger.warning("Resyncing open orders after a dropped DB write")
        request_open_orders(order_app)
    if order_app.resync_executions:
        order_app.resync_executions = False
        logger.warning("Resyncing executions after a dropped DB write")
        request_executions(order_app)


def run_daily_reconciliation(session, symbol, risk_gate):
    """Compare IBKR's broker-reported position against our own recorded fills
    (DEPLOYMENT.md §6.3) and trip the kill switch on any divergence.

    Position-only (see risk/reconciliation.py); cash reconciliation is a
    separate, unbuilt piece (ROADMAP.md). Reconciliation failure is a system
    fault, not a warning -- it halts trading via the existing sticky kill
    switch rather than merely logging.
    """
    result = reconcile_position(symbol, session.get_position(symbol))
    if not result.ok:
        logger.error(
            f"Reconciliation FAILED|symbol={symbol}|broker_position={result.broker_position}"
            f"|recorded_position={result.recorded_position}|divergence={result.divergence}"
        )
        risk_gate.trip_kill_switch(
            reason=f"position reconciliation divergence for {symbol}: "
                   f"broker={result.broker_position} recorded={result.recorded_position}"
        )
    else:
        logger.info(f"Reconciliation OK|symbol={symbol}|position={result.broker_position}")
    return result


def run_eod_invariant_checks(session, order_app, strategy_name, symbol, instance, client_id,
                             bar_size, what_to_show="TRADES", executions_grace_s=3.0,
                             sleep_fn=time.sleep):
    """Once daily after session close (trading_loop gates the call against utils.market_calendar.eod_check_time
    so this only ever runs once per ET trading date): resync this
    connection's open orders and executions from IBKR, refetch the day's
    intraday bars (self-heals a gap left by a dropped write or a missed
    poll), then run risk.eod_checks.run_eod_checks()'s pure-DB invariant
    suite and alert on any failure.

    Resync here is best-effort, not a hard guarantee: reconcile_open_orders()
    blocks on IBKR's own openOrderEnd event, but execDetailsEnd (unlike
    openOrderEnd) sets no wait event today (ib_app.py), so the executions
    resync is a fixed grace sleep rather than a real barrier -- acceptable for
    a once-daily, non-blocking audit. A fill that arrives after the grace
    period is only caught retroactively by tomorrow's daily reconciliation,
    not corrected in this run's alert.

    EOD failures alert (kind "eod_invariants", min_interval_s=0 -- sidesteps
    the usual per-kind throttle, which would otherwise drop a second real
    alert if a same-day process restart re-ran this check within 5 minutes of
    the first) but never trip the kill switch themselves: that's reserved for
    run_daily_reconciliation's broker-vs-recorded-position divergence, a
    different, already-covered invariant.
    """
    reconcile_open_orders(order_app, symbol)
    request_executions(order_app)
    sleep_fn(executions_grace_s)
    session.market_data.get_intraday_bars(
        symbol, bar_size=bar_size, duration="2 D", what_to_show=what_to_show,
    )

    result = eod_checks.run_eod_checks(
        instance=instance, strategy_name=strategy_name, symbol=symbol,
        client_id=client_id, broker_position=session.get_position(symbol),
        bar_size=bar_size, what_to_show=what_to_show,
    )
    if result.ok:
        logger.info(
            f"EOD invariant checks OK|instance={instance}|symbol={symbol}"
            f"|date={result.trading_date}"
        )
    else:
        logger.error(f"EOD invariant checks FAILED|instance={instance}|failures={result.failures}")
        send_alert("eod_invariants", eod_checks.format_alert_message(result), min_interval_s=0)
    return result


def reconnect_with_backoff(session, order_app, connect_orders_fn=connect_orders_handler,
                           sleep_fn=time.sleep):
    """
    Block until both the market-data/account session and the order
    connection are back up, retrying with increasing backoff. A dropped
    connection (Gateway's daily restart, an API disconnect, an IBKR
    maintenance window) is a routine event to tolerate, not an exception to
    propagate (DEPLOYMENT.md §6.2). Returns the (possibly new) order_app --
    once IBKR tears down ORDERS_CLIENT_ID's socket, the old IBApp reference
    is dead and callers must swap in the one returned here.
    """
    max_backoff_index = len(RECONNECT_BACKOFF_SECONDS) - 1
    attempt = 0
    while True:
        session_ok = session.is_connected
        order_ok = order_app.isConnected()
        if session_ok and order_ok:
            break
        delay = RECONNECT_BACKOFF_SECONDS[min(attempt, max_backoff_index)]
        logger.warning(f"Connection down (session={session_ok}, orders={order_ok}); "
                       f"retrying in {delay}s")
        # Alert once a stuck reconnect actually looks stuck (holding at max
        # backoff), then only every 10th attempt after -- a transient blip
        # that clears within a few retries should never page anyone.
        if attempt >= max_backoff_index and (attempt - max_backoff_index) % 10 == 0:
            send_alert(
                "reconnect_stuck",
                f"Still reconnecting after {attempt + 1} attempts "
                f"(session={session_ok}, orders={order_ok})",
            )
        sleep_fn(delay)
        try:
            if not session_ok:
                session.reconnect()
            if not order_ok:
                order_app = connect_orders_fn()
        except Exception as e:
            logger.error(f"Reconnect attempt failed: {e}")
        attempt += 1
    logger.info("Reconnected.")
    return order_app


def trading_loop(session, strategy, order_app, contract, risk_gate, symbol, strategy_name,
                 instance, client_id, what_to_show="TRADES", bar_feed=None,
                 today_fn=datetime.date.today, now_et_fn=None):
    """Run the live loop forever. `bar_feed` selects the polling mode: None
    (the default) polls the single latest daily bar every 60s; a `BarFeed`
    instance switches to intraday mode, which can emit zero, one, or several
    newly-completed bars per iteration and paces its own sleep to the bar
    boundary. Dedup doesn't depend on in-loop state: each bar is a cursor
    position (BarFeed's, for intraday) and each
    signal is independently guarded against a working order.

    `now_et_fn` returns the current tz-aware ET timestamp used to
    gate the once-daily EOD invariant check; injectable for tests, like
    `today_fn` above. The EOD check only ever runs for an intraday instance
    (`bar_feed is not None`) -- a daily-bar instance has no intraday session
    for the bar-count check to compare against.
    """
    logger.info("Starting live trading loop...")
    now_et_fn = now_et_fn or (lambda: market_calendar.to_et(pd.Timestamp.now(tz="UTC")))

    last_reconciliation_date = None
    last_eod_check_date = None
    while True:
        try:
            # External liveness signal (see docs/DEPLOYMENT.md 7.2): the Pi's
            # dead-man's switch watches for this over the shipped journal, not
            # for any particular business-logic log line, so it fires every
            # iteration regardless of what happens next.
            connected = session.is_connected and order_app.isConnected()
            logger.info(f"Heartbeat|status=alive|connected={connected}")

            if not connected:
                # Stop acting on stale signals immediately (§6.2 point 1) --
                # don't even attempt to fetch a bar over a dead connection;
                # reconnect before doing anything else.
                order_app = reconnect_with_backoff(session, order_app)
                continue

            session.poll_liveness()
            alert_persist_failures(session.drain_persist_failures(), "session")
            alert_persist_failures(order_app.drain_persist_failures(), "orders")
            handle_resync_flags(order_app)
            cancel_due_orders(order_app)

            # Once per calendar day (DEPLOYMENT.md §6.3), not once per bar --
            # this is a state-correctness audit, not a per-bar decision.
            today = today_fn()
            if today != last_reconciliation_date:
                run_daily_reconciliation(session, symbol, risk_gate)
                last_reconciliation_date = today

            # Once per ET trading date, once the day's last (delayed) bar has
            # landed -- an audit, not a
            # per-bar decision, same shape as the reconciliation gate above.
            if bar_feed is not None:
                now_et = now_et_fn()
                if (now_et.date() != last_eod_check_date
                        and now_et.time() >= market_calendar.eod_check_time(now_et.date())):
                    run_eod_invariant_checks(session, order_app, strategy_name, symbol,
                                             instance, client_id, bar_feed.bar_size, what_to_show)
                    last_eod_check_date = now_et.date()

            if bar_feed is None:
                bar = get_latest_bar(session, symbol, what_to_show)
                process_bar(strategy, bar, session, order_app, contract, risk_gate,
                           symbol, instance, client_id, strategy_name)
                time.sleep(60)
            else:
                for bar in bar_feed.get_new_bars():
                    process_bar(strategy, bar, session, order_app, contract, risk_gate,
                               symbol, instance, client_id, strategy_name)
                time.sleep(bar_feed.seconds_until_next_bar_end())
        except Exception as e:
            logger.error(f"Error in trading loop: {e}")
            send_alert("trading_loop_exception", str(e))
            time.sleep(5)


def _fail_startup(kind: str, message: str) -> None:
    logger.error(message)
    send_alert(kind, message)
    sys.exit(CONFIG_EXIT_CODE)


def main():
    parser = argparse.ArgumentParser(description="PaperStreet live trading engine")
    parser.add_argument(
        "--instance", required=True,
        help="Strategy instance name; must match a config/strategies/<instance>.toml "
             "file stem (see utils/engine_config.py)",
    )
    args = parser.parse_args()

    # Every callback that persists to SQLite (account/position snapshots, bar
    # cache) assumes the schema already exists; research scripts call this
    # themselves before connecting, but the live entrypoint never did, so a
    # fresh clone with no pre-existing DB file silently dropped every write
    # (caught, logged, not fatal) instead of failing loudly. Idempotent
    # (CREATE TABLE IF NOT EXISTS), so safe on every startup.
    initialize_db()

    try:
        config = load_instance_config(args.instance)
    except ConfigError as e:
        _fail_startup("config_invalid", f"Config validation failed: {e}")

    symbol = config.symbols[0]
    session = Session(account=ACCOUNT_NUMBER, client_id=config.session_client_id)

    try:
        enforce_paper_guard(config, session.account_ids)
    except ConfigError as e:
        session.disconnect()
        _fail_startup("paper_guard_refused", f"Paper guard refused: {e}")

    order_app = connect_orders_handler(config.orders_client_id)
    strategy = build_strategy(config.strategy, symbols=config.symbols, params=config.params)
    contract = ContractHandler.get_contract(symbol)

    # System-wide pre-trade risk enforcement (see risk/gate.py, docs/RISK.md).
    # Uses RiskConfig defaults sized to the $100k deployable track. Latches
    # persist to the risk_latches table so a kill-switch/loss-limit trip survives a restart and is shared with
    # any other engine process pointed at this same account.
    risk_gate = build_risk_gate(RiskConfig(latch_store=DbLatchStore(), account=ACCOUNT_NUMBER))
    strategy.on_start()

    # Broker is source of truth (DEPLOYMENT.md §6.1): a process restart can't
    # see its own in-flight orders in memory, only IBKR knows about them.
    # reconcile_open_orders() populates order_app.open_orders as a side effect,
    # which the working-order guard (_has_working_order) checks alongside the
    # DB -- so a working order found here is enough on its own to suppress a
    # duplicate resubmission on the first bar (docs/RISK.md, Working-order
    # guard).
    working_order = reconcile_open_orders(order_app, symbol)
    if working_order is not None:
        logger.warning(
            f"Startup reconciliation: found working {working_order['action']} order for "
            f"{symbol} (status={working_order['status']}); the working-order guard will "
            f"suppress a duplicate resubmission"
        )

    # Intraday bar_size (validated by load_instance_config) drives the
    # BarFeed + warm-up path; "1 day" uses the daily polling loop with no
    # cursor/warm-up needed.
    bar_feed = None
    if config.bar_size in BAR_SECONDS:
        bar_feed = BarFeed(session.market_data, symbol, bar_size=config.bar_size,
                           what_to_show=config.what_to_show)
        warm_up_strategy(strategy, bar_feed, symbol, config.what_to_show)

    try:
        trading_loop(session, strategy, order_app, contract, risk_gate, symbol, config.strategy,
                    config.instance, config.orders_client_id, config.what_to_show, bar_feed)
    finally:
        strategy.on_stop()
        session.disconnect()


def run_main() -> None:
    """Run `main()`; on any uncaught crash, alert and hard-exit non-zero.

    ibapi's socket reader is a non-daemon thread that lives while the socket
    is connected, so an exception that escapes before `main()`'s try/finally
    (e.g. warm-up) leaves the interpreter alive and systemd sees a healthy
    unit that never restarts. `os._exit` is deliberate: a normal exit would
    block joining that thread. `SystemExit` (config/paper-guard, code 78)
    passes through untouched.
    """
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:
        logger.exception(f"Engine crashed: {e}")
        try:
            # The POST runs on a daemon thread that os._exit would kill unsent.
            t = send_alert("engine_crashed", f"{type(e).__name__}: {e}", min_interval_s=0)
            if t is not None:
                t.join(timeout=5)
        except Exception:
            pass
        logging.shutdown()
        os._exit(1)


if __name__ == "__main__":
    run_main()
