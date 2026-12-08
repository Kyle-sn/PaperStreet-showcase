"""
Tests for risk/eod_checks.py. Every
check here is a pure DB read -- no TWS connection needed, same hermetic
pattern as tests/test_reconciliation.py and tests/test_risk_gate.py.
"""

import datetime
import json


from database import db as db_module
from database import trading as _tdb
from risk import eod_checks


# ---------------------------------------------------------------------------
# check_flat_at_eod
# ---------------------------------------------------------------------------

def test_check_flat_at_eod_ok_when_flat():
    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_flat_at_eod(result, "SPY", 0.0)
    assert result.ok


def test_check_flat_at_eod_fails_when_not_at_expected_position():
    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_flat_at_eod(result, "SPY", 10.0)
    assert not result.ok
    assert "10.0" in result.failures[0]


# ---------------------------------------------------------------------------
# check_no_open_orders
# ---------------------------------------------------------------------------

def test_check_no_open_orders_ok_when_all_terminal(temp_db):
    buy_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10, client_id=101)
    sell_id = _tdb.save_order(symbol="SPY", action="SELL", order_type="MKT", quantity=10, client_id=101)
    _tdb.update_order_status(buy_id, "Filled", filled_quantity=10, remaining_quantity=0)
    _tdb.update_order_status(sell_id, "Cancelled")

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_no_open_orders(result, 101)
    assert result.ok


def test_check_no_open_orders_fails_when_a_working_order_remains(temp_db):
    order_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10, client_id=101)
    _tdb.update_order_status(order_id, "PreSubmitted")

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_no_open_orders(result, 101)

    assert not result.ok
    assert str(order_id) in result.failures[0]


def test_check_no_open_orders_ignores_other_clients(temp_db):
    order_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10, client_id=101)
    _tdb.update_order_status(order_id, "PreSubmitted")

    result = eod_checks.EodCheckResult("canary_zrevert", "QQQ", datetime.date(2026, 9, 30))
    eod_checks.check_no_open_orders(result, 102)
    assert result.ok


# ---------------------------------------------------------------------------
# check_filled_quantity_matches_executions
# ---------------------------------------------------------------------------

def _dated_now(conn, order_id, iso_date):
    conn.execute(
        "UPDATE orders SET created_at = ? WHERE id = ?",
        (f"{iso_date}T15:00:00.000Z", order_id),
    )


def test_check_filled_quantity_matches_executions_ok_when_consistent(temp_db):
    order_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10, client_id=101)
    _tdb.update_order_status(order_id, "Filled", filled_quantity=10, remaining_quantity=0)
    _tdb.save_execution(symbol="SPY", side="BOT", shares=10, price=500.0,
                        executed_at="2026-09-30T15:05:00.000Z", ib_exec_id="e1", order_id=order_id)
    with db_module.get_connection() as conn:
        _dated_now(conn, order_id, "2026-09-30")

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_filled_quantity_matches_executions(result, 101, datetime.date(2026, 9, 30))
    assert result.ok


def test_check_filled_quantity_matches_executions_fails_on_mismatch(temp_db):
    order_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10, client_id=101)
    # filled_quantity says 10, but only 4 shares were ever actually recorded as executed.
    _tdb.update_order_status(order_id, "Filled", filled_quantity=10, remaining_quantity=0)
    _tdb.save_execution(symbol="SPY", side="BOT", shares=4, price=500.0,
                        executed_at="2026-09-30T15:05:00.000Z", ib_exec_id="e1", order_id=order_id)
    with db_module.get_connection() as conn:
        _dated_now(conn, order_id, "2026-09-30")

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_filled_quantity_matches_executions(result, 101, datetime.date(2026, 9, 30))
    assert not result.ok
    assert str(order_id) in result.failures[0]


def test_check_filled_quantity_matches_executions_ignores_other_dates(temp_db):
    order_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10, client_id=101)
    _tdb.update_order_status(order_id, "Filled", filled_quantity=10, remaining_quantity=0)
    with db_module.get_connection() as conn:
        _dated_now(conn, order_id, "2026-09-29")

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    eod_checks.check_filled_quantity_matches_executions(result, 101, datetime.date(2026, 9, 30))
    assert result.ok


# ---------------------------------------------------------------------------
# check_signal_order_links
# ---------------------------------------------------------------------------

def _set_signal_at(signal_id, iso_date):
    """Pin a strategy_signals row's signal_at to a specific date rather than
    letting it default to SQLite's own UTC "now" -- a test that compares
    against datetime.date.today() (Python's *local* date) would otherwise be
    exposed to the same day-boundary flakiness check_bar_count's/the orphan
    checks' tests below deliberately avoid via a fixed date."""
    with db_module.get_connection() as conn:
        conn.execute(
            "UPDATE strategy_signals SET signal_at = ? WHERE id = ?",
            (f"{iso_date}T15:00:00.000Z", signal_id),
        )


def test_check_signal_order_links_ok_when_none_orphaned(temp_db):
    d = datetime.date(2026, 9, 30)
    order_id = _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10)
    sig_id = _tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action="BUY",
                              quantity=10, instance="canary_metronome")
    _tdb.mark_signal_executed(sig_id, order_id)
    _set_signal_at(sig_id, d.isoformat())

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_signal_order_links(result, "canary_metronome", d)
    assert result.ok


def test_check_signal_order_links_fails_on_orphan(temp_db):
    d = datetime.date(2026, 9, 30)
    sig_id = _tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action="BUY",
                              quantity=10, instance="canary_metronome")
    # Point the signal at a non-existent order id, bypassing the FK
    # constraint (foreign_keys=ON would otherwise refuse this insert) --
    # simulating the "should be unreachable" state the check defends against.
    with db_module.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("UPDATE strategy_signals SET order_id = 999999 WHERE id = ?", (sig_id,))
    _set_signal_at(sig_id, d.isoformat())

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_signal_order_links(result, "canary_metronome", d)
    assert not result.ok
    assert str(sig_id) in result.failures[0]


# ---------------------------------------------------------------------------
# expected_metronome_action_count / check_metronome_action_count
# ---------------------------------------------------------------------------

def test_expected_metronome_action_count_full_regular_day():
    # 10:00-15:30 every 30 min = 12 points, all strictly before the regular
    # day's 15:35 flatten.
    assert eod_checks.expected_metronome_action_count(datetime.date(2026, 9, 30)) == 12


def test_expected_metronome_action_count_early_close_day():
    # Day after Thanksgiving: flatten at 12:35, so only the 10:00/10:30/.../
    # 12:30 points (6) are reached before it.
    assert eod_checks.expected_metronome_action_count(datetime.date(2026, 11, 27)) == 6


def _save_metronome_signal(symbol, phase, instance="canary_metronome", action="BUY",
                           trading_date=None):
    sig_id = _tdb.save_signal(
        strategy_name="canary_metronome", symbol=symbol, action=action, quantity=10,
        instance=instance, decision_state=json.dumps({"phase": phase}),
    )
    if trading_date is not None:
        _set_signal_at(sig_id, trading_date.isoformat())
    return sig_id


def test_check_metronome_action_count_ok_when_matching(temp_db, monkeypatch):
    d = datetime.date(2026, 9, 30)
    monkeypatch.setattr(eod_checks, "expected_metronome_action_count", lambda d: 2)
    _save_metronome_signal("SPY", "cycle", trading_date=d)
    _save_metronome_signal("SPY", "cycle", trading_date=d)
    _save_metronome_signal("SPY", "probe", action=None, trading_date=d)

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_metronome_action_count(result, "canary_metronome", "SPY", d)
    assert result.ok


def test_check_metronome_action_count_fails_on_mismatch(temp_db, monkeypatch):
    d = datetime.date(2026, 9, 30)
    monkeypatch.setattr(eod_checks, "expected_metronome_action_count", lambda d: 3)
    _save_metronome_signal("SPY", "cycle", trading_date=d)

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_metronome_action_count(result, "canary_metronome", "SPY", d)
    assert not result.ok
    assert "1 != expected 3" in result.failures[0]


def test_check_metronome_action_count_ignores_non_cycle_phases(temp_db, monkeypatch):
    d = datetime.date(2026, 9, 30)
    monkeypatch.setattr(eod_checks, "expected_metronome_action_count", lambda d: 0)
    _save_metronome_signal("SPY", "flatten", trading_date=d)
    _save_metronome_signal("SPY", "probe", action=None, trading_date=d)

    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_metronome_action_count(result, "canary_metronome", "SPY", d)
    assert result.ok


# ---------------------------------------------------------------------------
# check_bar_count
# ---------------------------------------------------------------------------

def _upsert_intraday_bars(symbol, n, bar_size="5 mins", start="2026-09-30 09:30:00"):
    from database import market_data as _mdb
    import pandas as pd
    start_ts = pd.Timestamp(start, tz="UTC")
    bars = [
        {"datetime": start_ts + pd.Timedelta(minutes=5 * i),
         "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}
        for i in range(n)
    ]
    _mdb.upsert_bars(symbol, bars, bar_size=bar_size)


def test_check_bar_count_ok_when_full_session_present(temp_db):
    d = datetime.date(2026, 9, 30)
    _upsert_intraday_bars("SPY", 78)  # 9:30-16:00 regular session / 5-min bars
    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_bar_count(result, "SPY", "5 mins", d)
    assert result.ok


def test_check_bar_count_fails_when_bars_are_missing(temp_db):
    d = datetime.date(2026, 9, 30)
    _upsert_intraday_bars("SPY", 70)
    result = eod_checks.EodCheckResult("canary_metronome", "SPY", d)
    eod_checks.check_bar_count(result, "SPY", "5 mins", d)
    assert not result.ok
    assert "70 != expected 78" in result.failures[0]


# ---------------------------------------------------------------------------
# run_eod_checks / format_alert_message
# ---------------------------------------------------------------------------

def test_run_eod_checks_all_ok(temp_db, monkeypatch):
    monkeypatch.setattr(eod_checks, "expected_metronome_action_count", lambda d: 0)
    d = datetime.date(2026, 9, 30)
    _upsert_intraday_bars("SPY", 78)

    result = eod_checks.run_eod_checks(
        instance="canary_metronome", strategy_name="canary_metronome", symbol="SPY",
        client_id=101, broker_position=0.0, bar_size="5 mins", trading_date=d,
    )
    assert result.ok


def test_run_eod_checks_skips_metronome_check_for_other_strategies(temp_db):
    d = datetime.date(2026, 9, 30)
    _upsert_intraday_bars("QQQ", 78)

    result = eod_checks.run_eod_checks(
        instance="canary_zrevert", strategy_name="canary_zrevert", symbol="QQQ",
        client_id=102, broker_position=0.0, bar_size="5 mins", trading_date=d,
    )
    assert result.ok


def test_run_eod_checks_skips_bar_count_for_daily_bar_size(temp_db):
    d = datetime.date(2026, 9, 30)
    result = eod_checks.run_eod_checks(
        instance="spy_bench", strategy_name="buy_and_hold", symbol="SPY",
        client_id=101, broker_position=0.0, bar_size="1 day", trading_date=d,
    )
    assert result.ok


def test_run_eod_checks_uses_today_fn_when_no_trading_date_given(temp_db):
    result = eod_checks.run_eod_checks(
        instance="spy_bench", strategy_name="buy_and_hold", symbol="SPY",
        client_id=101, broker_position=0.0, bar_size="1 day",
        today_fn=lambda: datetime.date(2026, 9, 30),
    )
    assert result.trading_date == datetime.date(2026, 9, 30)


def test_format_alert_message_ok():
    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    msg = eod_checks.format_alert_message(result)
    assert "all invariants OK" in msg


def test_format_alert_message_consolidates_failures():
    result = eod_checks.EodCheckResult("canary_metronome", "SPY", datetime.date(2026, 9, 30))
    result.fail("failure one")
    result.fail("failure two")
    msg = eod_checks.format_alert_message(result)
    assert "2 failure(s)" in msg
    assert "failure one" in msg and "failure two" in msg
