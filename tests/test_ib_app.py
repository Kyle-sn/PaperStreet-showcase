"""
Pytest version of IBApp callback tests. No TWS connection required — EWrapper
callbacks are invoked directly to verify that state is updated correctly.
"""

import threading
from unittest.mock import MagicMock
from decimal import Decimal


import ib_app
from database import trading as tdb
from ib_app import IBApp


# ---------------------------------------------------------------------------
# nextValidId / order ID
# ---------------------------------------------------------------------------

def test_next_valid_id_sets_order_id():
    app = IBApp()
    assert app.nextOrderId is None
    app.nextValidId(42)
    assert app.nextOrderId == 42


def test_get_next_order_id_returns_and_increments(mock_app):
    first = mock_app.get_next_order_id()
    second = mock_app.get_next_order_id()
    assert first == 1
    assert second == 2


def test_get_next_order_id_thread_safe(mock_app):
    mock_app.nextOrderId = 1
    ids = []
    lock = threading.Lock()

    def grab():
        oid = mock_app.get_next_order_id()
        with lock:
            ids.append(oid)

    threads = [threading.Thread(target=grab) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(ids) == 20
    assert len(set(ids)) == 20, f"Duplicate IDs: {sorted(ids)}"


# ---------------------------------------------------------------------------
# updatePortfolio / get_position
# ---------------------------------------------------------------------------

def test_update_portfolio_stores_position(mock_app, make_contract):
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("100"),
                             500.0, 50000.0, 490.0, 1000.0, 200.0, "U123")
    assert mock_app.get_position("SPY") == 100.0


def test_update_portfolio_zero_removes_symbol(mock_app, make_contract):
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("100"),
                             500.0, 50000.0, 490.0, 1000.0, 200.0, "U123")
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("0"),
                             500.0, 0.0, 490.0, 0.0, 0.0, "U123")
    assert mock_app.get_position("SPY") == 0.0
    assert "SPY" not in mock_app.positions


def test_get_position_unknown_symbol_returns_zero(mock_app):
    assert mock_app.get_position("AAPL") == 0.0


def test_update_portfolio_overwrites_with_latest(mock_app, make_contract):
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("50"),
                             500.0, 25000.0, 490.0, 500.0, 100.0, "U123")
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("75"),
                             502.0, 37650.0, 491.0, 825.0, 150.0, "U123")
    assert mock_app.get_position("SPY") == 75.0


def test_update_portfolio_tracks_multiple_symbols(mock_app, make_contract):
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("100"),
                             500.0, 50000.0, 490.0, 1000.0, 200.0, "U123")
    mock_app.updatePortfolio(make_contract("QQQ"), Decimal("50"),
                             400.0, 20000.0, 395.0, 250.0, 50.0, "U123")
    assert mock_app.get_position("SPY") == 100.0
    assert mock_app.get_position("QQQ") == 50.0
    assert mock_app.get_position("IWM") == 0.0


# ---------------------------------------------------------------------------
# updateAccountValue
# ---------------------------------------------------------------------------

def test_update_account_value_cash_balance(mock_app):
    mock_app.updateAccountValue("TotalCashBalance", "100000.50", "USD", "U123")
    assert mock_app.get_current_cash_balance() == 100000.50


def test_update_account_value_maintenance_margin(mock_app):
    mock_app.updateAccountValue("MaintMarginReq", "5000.00", "USD", "U123")
    assert mock_app.get_current_maintenance_margin() == 5000.00


def test_update_account_value_initial_margin(mock_app):
    mock_app.updateAccountValue("InitMarginReq", "3000.00", "USD", "U123")
    assert mock_app.account["initial_margin"] == 3000.00


def test_update_account_value_realized_pnl(mock_app):
    mock_app.updateAccountValue("RealizedPnL", "750.00", "USD", "U123")
    assert mock_app.get_realized_pnl() == 750.00


def test_update_account_value_unrealized_pnl(mock_app):
    mock_app.updateAccountValue("UnrealizedPnL", "1250.75", "USD", "U123")
    assert mock_app.get_unrealized_pnl() == 1250.75


def test_update_account_value_non_usd_cash_ignored(mock_app):
    mock_app.updateAccountValue("TotalCashBalance", "100000.00", "USD", "U123")
    mock_app.updateAccountValue("TotalCashBalance", "9999.00", "EUR", "U123")
    assert mock_app.get_current_cash_balance() == 100000.00


def test_account_values_start_as_none():
    app = IBApp()
    assert app.get_current_cash_balance() is None
    assert app.get_current_maintenance_margin() is None
    assert app.account["initial_margin"] is None
    assert app.get_realized_pnl() is None
    assert app.get_unrealized_pnl() is None


# ---------------------------------------------------------------------------
# error callback
# ---------------------------------------------------------------------------

def test_error_info_codes_do_not_raise(mock_app):
    mock_app.error(-1, 0, 2104, "Market data farm connection is OK:usfuture")
    mock_app.error(-1, 0, 2106, "HMDS data farm connection is OK:ushmds")
    mock_app.error(-1, 0, 2158, "Sec-def data farm connection is OK:secdefil")


def test_error_real_error_does_not_raise(mock_app, temp_db):
    # req_id doubles as an IB order id for order-level errors (see below), so
    # this needs a real (temp) DB to hit get_order_db_id() without a table
    # lookup blowing up on a codebase-relative data/paperstreet.db that may
    # not have been initialized yet (exactly the run_live.py gap this guards).
    mock_app.error(1, 0, 200, "No security definition has been found for the request")
    mock_app.error(1, 0, 162, "Historical Market Data Service error message")


def test_error_order_rejection_alerts(mock_app, temp_db, monkeypatch):
    alerts = []
    monkeypatch.setattr(ib_app, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1)

    mock_app.error(1, 0, 321, "Error validating request.-'v' : cause - The API "
                          "interface is currently in Read-Only mode.")

    assert len(alerts) == 1
    kind, message = alerts[0]
    assert kind == "order_rejected"
    assert "321" in message


def test_error_order_rejection_updates_db_status(mock_app, temp_db):
    # IBKR validates and rejects some orders (e.g. 321 Read-Only API) before
    # they ever enter the book, so orderStatus never fires for them and the
    # row would stay 'PENDING' forever without this. See ib_app.py::error().
    order_db_id = tdb.save_order(
        symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1,
    )
    mock_app.error(1, 0, 321, "Error validating request.-'v' : cause - The API "
                          "interface is currently in Read-Only mode.")
    with tdb.get_connection() as conn:
        row = conn.execute(
            "SELECT status, filled_quantity, remaining_quantity, why_held "
            "FROM orders WHERE id = ?", (order_db_id,),
        ).fetchone()
    assert row["status"] == "REJECTED"
    assert row["filled_quantity"] == 0
    assert row["remaining_quantity"] == 0
    assert "Read-Only" in row["why_held"]


def test_error_advisory_code_does_not_reject_order(mock_app, temp_db, monkeypatch):
    # 399 is an advisory ("order queued until market open"), not a rejection --
    # the order still proceeds to a real orderStatus. An earlier cut of this
    # fix treated any non-farm-status error as a rejection and would have
    # stomped a legitimately-proceeding order back to REJECTED.
    alerts = []
    monkeypatch.setattr(ib_app, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    order_db_id = tdb.save_order(
        symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1,
    )
    mock_app.error(1, 0, 399, "Order Message:\nBUY 65 SPY ARCA\nWarning: Your "
                          "order will not be placed at the exchange until "
                          "2026-09-24 09:30:00 US/Eastern.")
    assert alerts == []  # advisory, not a hard rejection -- no alert
    with tdb.get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM orders WHERE id = ?", (order_db_id,),
        ).fetchone()
    assert row["status"] == "PENDING"


def test_error_unmatched_req_id_does_not_touch_db(mock_app, temp_db):
    # req_id here is a historical-data/market-data request id, not an order
    # id -- no order row exists with that ib_order_id, so this must be a
    # no-op rather than mistakenly rejecting an unrelated (or nonexistent) order.
    mock_app.error(3001, 0, 2188, "Up-to-the-second historical data requires "
                              "additional subscription for the API.")
    assert tdb.get_order_db_id(3001, client_id=None) is None


# ---------------------------------------------------------------------------
# openOrder / openOrderEnd -- startup reconciliation (DEPLOYMENT.md §6.1)
# ---------------------------------------------------------------------------

def _order(action="BUY", quantity=65, perm_id=999):
    from ibapi.order import Order
    o = Order()
    o.action = action
    o.totalQuantity = quantity
    o.permId = perm_id
    return o


def _order_state(status="PreSubmitted"):
    from ibapi.order_state import OrderState
    s = OrderState()
    s.status = status
    return s


def test_open_order_tracks_in_memory(mock_app, make_contract):
    mock_app.openOrder(1, make_contract("SPY"), _order(), _order_state())
    assert mock_app.open_orders[1] == {
        "symbol": "SPY", "action": "BUY", "quantity": 65.0,
        "perm_id": 999, "status": "PreSubmitted",
    }


def test_open_order_self_heals_db_status_and_perm_id(mock_app, temp_db, make_contract):
    # _order() leaves Order.clientId at its ibapi default of 0 (a real client
    # id, not a sentinel -- see ib_app.py::_is_foreign_callback), so the saved
    # row must share it for get_order_db_id() to resolve the self-heal target.
    order_db_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT",
                                 quantity=65, ib_order_id=1, client_id=0)
    mock_app.openOrder(1, make_contract("SPY"), _order(), _order_state("PreSubmitted"))
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT status, ib_perm_id FROM orders WHERE id = ?",
                           (order_db_id,)).fetchone()
    assert row["status"] == "PreSubmitted"
    assert row["ib_perm_id"] == 999


def test_open_order_does_not_zero_out_fill_progress(mock_app, temp_db, make_contract):
    # openOrder() carries no filled/remaining/avg_fill_price -- must not stomp
    # a partially-filled order's recorded progress (see update_order_status_only).
    order_db_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT",
                                 quantity=65, ib_order_id=1, client_id=0)
    tdb.update_order_status(order_db_id, status="Filled", filled_quantity=65,
                            remaining_quantity=0, avg_fill_price=764.07)
    mock_app.openOrder(1, make_contract("SPY"), _order(), _order_state("PreSubmitted"))
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT filled_quantity, avg_fill_price FROM orders WHERE id = ?",
                           (order_db_id,)).fetchone()
    assert row["filled_quantity"] == 65
    assert row["avg_fill_price"] == 764.07


def test_open_order_no_matching_db_row_does_not_raise(mock_app, temp_db, make_contract):
    mock_app.openOrder(999, make_contract("SPY"), _order(), _order_state())
    assert mock_app.open_orders[999]["symbol"] == "SPY"


def test_open_order_end_sets_event(mock_app):
    assert not mock_app._open_order_end_event.is_set()
    mock_app.openOrderEnd()
    assert mock_app._open_order_end_event.is_set()


# ---------------------------------------------------------------------------
# managedAccounts
# ---------------------------------------------------------------------------

def test_managed_accounts_parses_comma_separated_list(mock_app):
    mock_app.managedAccounts("DU123456,DU789012")
    assert mock_app.account_ids == ["DU123456", "DU789012"]


def test_managed_accounts_strips_whitespace_and_drops_empties(mock_app):
    mock_app.managedAccounts(" DU123456 , , DU789012 ")
    assert mock_app.account_ids == ["DU123456", "DU789012"]


def test_account_ids_start_empty():
    app = IBApp()
    assert app.account_ids == []


# ---------------------------------------------------------------------------
# _is_foreign_callback / foreign-client filtering (Gateway's Master API Client
# ID may see other clients' callbacks once a second engine process is
# connected)
# ---------------------------------------------------------------------------

def test_is_foreign_callback_true_on_mismatch():
    app = IBApp()
    app.clientId = 101
    assert app._is_foreign_callback(102) is True


def test_is_foreign_callback_false_on_match():
    app = IBApp()
    app.clientId = 101
    assert app._is_foreign_callback(101) is False


def test_is_foreign_callback_false_when_own_client_id_unknown(mock_app):
    # mock_app never calls connect(), so self.clientId is None -- "unknown",
    # not a positive mismatch, so never treated as foreign.
    assert mock_app._is_foreign_callback(999) is False


def test_open_order_skips_db_write_and_registry_for_foreign_client(temp_db, make_contract):
    app = IBApp()
    app.conn = None
    app.clientId = 101
    order_db_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT",
                                 quantity=65, ib_order_id=1, client_id=999)
    app.openOrder(1, make_contract("SPY"), _order(), _order_state("PreSubmitted"))
    assert 1 not in app.open_orders
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_db_id,)).fetchone()
    assert row["status"] == "PENDING"


def test_order_status_skips_db_write_for_foreign_client(mock_app, temp_db):
    mock_app.clientId = 101
    order_db_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT",
                                 quantity=65, ib_order_id=1, client_id=999)
    mock_app.orderStatus(
        order_id=1, status="Filled", filled=Decimal("65"), remaining=Decimal("0"),
        avg_fill_price=500.0, perm_id=1, parent_id=0, last_fill_price=500.0,
        client_id=999, why_held="", mkt_cap_price=0.0,
    )
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_db_id,)).fetchone()
    assert row["status"] == "PENDING"


def test_order_status_writes_db_for_matching_client(mock_app, temp_db):
    mock_app.clientId = 101
    order_db_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT",
                                 quantity=65, ib_order_id=1, client_id=101)
    mock_app.orderStatus(
        order_id=1, status="Filled", filled=Decimal("65"), remaining=Decimal("0"),
        avg_fill_price=500.0, perm_id=1, parent_id=0, last_fill_price=500.0,
        client_id=101, why_held="", mkt_cap_price=0.0,
    )
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_db_id,)).fetchone()
    assert row["status"] == "Filled"


def test_exec_details_skips_db_write_for_foreign_client(mock_app, temp_db, make_contract):
    from ibapi.execution import Execution
    mock_app.clientId = 101
    execution = Execution()
    execution.execId = "foreign-1"
    execution.orderId = 1
    execution.clientId = 999
    execution.side = "BOT"
    execution.shares = 10
    execution.price = 500.0
    execution.time = "20260101 09:30:00"
    mock_app.execDetails(1, make_contract("SPY"), execution)
    with tdb.get_connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM executions WHERE ib_exec_id = 'foreign-1'"
        ).fetchone()[0]
    assert count == 0


# ---------------------------------------------------------------------------
# _persist -- dropped DB writes from callbacks are queued, not silently lost
# ---------------------------------------------------------------------------

def test_persist_runs_fn_and_queues_nothing_on_success(mock_app):
    calls = []
    mock_app._persist("order", lambda: calls.append(1))
    assert calls == [1]
    assert mock_app.drain_persist_failures() == []


def test_persist_queues_failure_and_does_not_raise(mock_app):
    def _boom():
        raise RuntimeError("disk full")
    mock_app._persist("account", _boom)
    failures = mock_app.drain_persist_failures()
    assert len(failures) == 1
    assert failures[0]["kind"] == "account"
    assert "disk full" in failures[0]["error"]
    assert failures[0]["locked"] is False


def test_persist_flags_lock_error(mock_app):
    import sqlite3
    def _boom():
        raise sqlite3.OperationalError("database is locked")
    mock_app._persist("position", _boom)
    failures = mock_app.drain_persist_failures()
    assert failures[0]["locked"] is True


def test_persist_order_failure_sets_resync_orders(mock_app):
    mock_app._persist("order", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert mock_app.resync_orders is True
    assert mock_app.resync_executions is False


def test_persist_execution_failure_sets_resync_executions(mock_app):
    mock_app._persist("execution", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert mock_app.resync_executions is True
    assert mock_app.resync_orders is False


def test_persist_position_or_commission_failure_does_not_set_resync_flags(mock_app):
    mock_app._persist("position", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    mock_app._persist("commission", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert mock_app.resync_orders is False
    assert mock_app.resync_executions is False


def test_drain_persist_failures_clears_the_queue(mock_app):
    mock_app._persist("order", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert len(mock_app.drain_persist_failures()) == 1
    assert mock_app.drain_persist_failures() == []


def test_update_portfolio_db_failure_is_queued_not_raised(mock_app, make_contract, monkeypatch):
    import database.account as adb_module
    monkeypatch.setattr(
        adb_module, "save_position_snapshot",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    mock_app.updatePortfolio(make_contract("SPY"), Decimal("100"),
                             500.0, 50000.0, 490.0, 1000.0, 200.0, "U123")
    failures = mock_app.drain_persist_failures()
    assert len(failures) == 1
    assert failures[0]["kind"] == "position"
    # In-memory position state still updates even though the snapshot write failed.
    assert mock_app.get_position("SPY") == 100.0


def test_exec_details_db_failure_sets_resync_executions(mock_app, temp_db, make_contract, monkeypatch):
    from ibapi.execution import Execution
    monkeypatch.setattr(
        tdb, "save_execution",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    execution = Execution()
    execution.execId = "1"
    execution.orderId = 1
    execution.permId = 0
    execution.side = "BOT"
    execution.shares = 10
    execution.price = 500.0
    execution.time = "20260101 09:30:00"
    execution.acctNumber = "U123"
    execution.cumQty = 10
    execution.avgPrice = 500.0
    execution.liquidation = 0
    execution.exchange = "ARCA"
    mock_app.execDetails(1, make_contract("SPY"), execution)
    assert mock_app.resync_executions is True
    assert len(mock_app.drain_persist_failures()) == 1


# ---------------------------------------------------------------------------
# Liveness probe / account-summary poll
# ---------------------------------------------------------------------------

def test_current_time_reply_stamps_connection_probe(mock_app):
    assert mock_app.get_last_connection_ok() is None
    mock_app.currentTime(1_790_000_000)
    assert mock_app.get_last_connection_ok() is not None


def test_account_summary_end_stamps_heartbeat_and_cancels(mock_app):
    mock_app.reqAccountSummary = MagicMock()
    mock_app.cancelAccountSummary = MagicMock()
    mock_app.request_account_summary("DU1")
    assert mock_app.get_last_heartbeat() is None

    mock_app.accountSummary(4001, "DU1", "UnrealizedPnL", "12.5", "USD")
    mock_app.accountSummary(4001, "DU1", "RealizedPnL", "-3.0", "USD")
    mock_app.accountSummaryEnd(4001)

    assert mock_app.get_unrealized_pnl() == 12.5
    assert mock_app.get_realized_pnl() == -3.0
    assert mock_app.get_last_heartbeat() is not None
    mock_app.cancelAccountSummary.assert_called_once_with(4001)


def test_account_summary_ignores_non_usd_and_non_numeric(mock_app):
    mock_app.accountSummary(4001, "DU1", "NetLiquidation", "100.0", "EUR")
    mock_app.accountSummary(4001, "DU1", "NetLiquidation", "n/a", "USD")
    assert mock_app.account["net_liquidation"] is None


def test_request_account_summary_cancels_outstanding_request(mock_app):
    mock_app.reqAccountSummary = MagicMock()
    mock_app.cancelAccountSummary = MagicMock()
    mock_app.request_account_summary("DU1")
    mock_app.cancelAccountSummary.assert_not_called()
    mock_app.request_account_summary("DU1")  # first never ended
    mock_app.cancelAccountSummary.assert_called_once_with(4001)
    assert mock_app.reqAccountSummary.call_count == 2


# ---------------------------------------------------------------------------
# error callback -- historical request rejection
# ---------------------------------------------------------------------------

def test_error_rejecting_historical_request_sets_error_and_event(mock_app):
    mock_app._historical_data_event.clear()
    mock_app.error(3001, 1793387324977, 162,
                   "Historical Market Data Service error message:Trading TWS "
                   "session is connected from a different IP address")
    assert mock_app.historical_data_error[0] == 162
    assert mock_app._historical_data_event.is_set()


def test_error_historical_warning_does_not_end_request(mock_app):
    # 2188 is a delayed-data notice; the bars still arrive.
    mock_app._historical_data_event.clear()
    mock_app.historical_data_error = None
    mock_app.error(3001, 0, 2188, "Up-to-the-second historical data requires "
                                  "additional subscription for the API.")
    assert mock_app.historical_data_error is None
    assert not mock_app._historical_data_event.is_set()


def test_error_other_req_id_does_not_end_historical_request(mock_app, temp_db):
    mock_app._historical_data_event.clear()
    mock_app.historical_data_error = None
    mock_app.error(7, 0, 201, "Order rejected")
    assert mock_app.historical_data_error is None
    assert not mock_app._historical_data_event.is_set()


# ---------------------------------------------------------------------------
# open_orders registry only holds working orders
# ---------------------------------------------------------------------------

def _order_status(app, order_id, status, perm_id=999):
    from decimal import Decimal
    app.orderStatus(order_id, status, Decimal(0), Decimal(10), 0.0, perm_id,
                    0, 0.0, 0, "", 0.0)


def test_order_status_cancel_removes_working_order(mock_app, make_contract):
    # Regression: a cancel reported only via orderStatus left the openOrder
    # entry as "Submitted", blocking the symbol's signals for the whole day.
    mock_app.openOrder(12, make_contract("SPY"), _order(), _order_state("Submitted"))
    assert 12 in mock_app.open_orders
    _order_status(mock_app, 12, "Cancelled")
    assert 12 not in mock_app.open_orders


def test_order_status_fill_removes_working_order(mock_app, make_contract):
    mock_app.openOrder(12, make_contract("SPY"), _order(), _order_state("Submitted"))
    _order_status(mock_app, 12, "Filled")
    assert 12 not in mock_app.open_orders


def test_order_status_non_terminal_updates_tracked_status(mock_app, make_contract):
    mock_app.openOrder(12, make_contract("SPY"), _order(), _order_state("PreSubmitted"))
    _order_status(mock_app, 12, "Submitted")
    assert mock_app.open_orders[12]["status"] == "Submitted"


def test_order_status_does_not_track_untracked_order(mock_app):
    _order_status(mock_app, 12, "Submitted")
    assert 12 not in mock_app.open_orders


def test_open_order_terminal_status_removes_entry(mock_app, make_contract):
    mock_app.openOrder(12, make_contract("SPY"), _order(), _order_state("Submitted"))
    mock_app.openOrder(12, make_contract("SPY"), _order(), _order_state("Filled"))
    assert 12 not in mock_app.open_orders
