"""
Tests for orders/order_handler.py. No TWS connection required — app.placeOrder
is replaced with a MagicMock so no socket writes occur.
"""

import pytest
from unittest.mock import MagicMock
from ibapi.contract import Contract

from ib_app import IBApp
from orders.order_handler import (
    PlacedOrder,
    cancel_due_orders,
    cancel_order,
    place_order,
    reconcile_open_orders,
)
from orders.order_types import market_order, limit_order


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def app_with_id(temp_db):
    """IBApp with nextValidId fired at 1 and placeOrder mocked (DB redirected to temp)."""
    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    return app


@pytest.fixture
def spy_contract():
    c = Contract()
    c.symbol = "SPY"
    c.secType = "STK"
    c.exchange = "SMART"
    c.currency = "USD"
    return c


# ---------------------------------------------------------------------------
# place_order
# ---------------------------------------------------------------------------

def test_place_order_calls_place_order_once(app_with_id, spy_contract):
    place_order(app_with_id, spy_contract, market_order("BUY", 10))
    app_with_id.placeOrder.assert_called_once()


def test_place_order_uses_correct_order_id(spy_contract, temp_db):
    app = IBApp()
    app.nextValidId(5)
    app.placeOrder = MagicMock()

    place_order(app, spy_contract, market_order("BUY", 10))

    order_id, _, _ = app.placeOrder.call_args[0]
    assert order_id == 5


def test_place_order_passes_contract_and_order_unchanged(app_with_id, spy_contract):
    order = limit_order("SELL", 25, 500.00)
    place_order(app_with_id, spy_contract, order)

    _, passed_contract, passed_order = app_with_id.placeOrder.call_args[0]
    assert passed_contract is spy_contract
    assert passed_order is order


def test_place_order_increments_id_on_successive_calls(app_with_id, spy_contract):
    place_order(app_with_id, spy_contract, market_order("BUY", 10))
    place_order(app_with_id, spy_contract, market_order("SELL", 10))

    calls = app_with_id.placeOrder.call_args_list
    first_id = calls[0][0][0]
    second_id = calls[1][0][0]
    assert second_id == first_id + 1


def test_place_order_fails_closed_on_db_save_error(app_with_id, spy_contract, monkeypatch):
    # A DB save failure must NOT still submit the order to IBKR (no
    # db_id=0-but-submit-anyway fallback).
    import database.trading as tdb_module
    monkeypatch.setattr(
        tdb_module, "save_order",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("disk full")),
    )
    result = place_order(app_with_id, spy_contract, market_order("BUY", 10))
    assert result == PlacedOrder("db_failed", None, None, app_with_id.clientId, None)
    app_with_id.placeOrder.assert_not_called()


def test_place_order_fails_closed_alerts(app_with_id, spy_contract, monkeypatch):
    import database.trading as tdb_module
    import orders.order_handler as oh_module
    monkeypatch.setattr(
        tdb_module, "save_order",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("disk full")),
    )
    alerts = []
    monkeypatch.setattr(oh_module, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    place_order(app_with_id, spy_contract, market_order("BUY", 10))
    assert len(alerts) == 1
    assert alerts[0][0] == "order_db_save_failed"


def test_place_order_passes_app_client_id_to_save_order(app_with_id, spy_contract, temp_db):
    # Orders are keyed by the placing client's id so two engine processes' orders never collide.
    import database.trading as tdb
    app_with_id.clientId = 101
    result = place_order(app_with_id, spy_contract, market_order("BUY", 10))
    assert result.status == "submitted"
    assert result.client_id == 101
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT client_id FROM orders WHERE id = ?", (result.db_id,)).fetchone()
    assert row["client_id"] == 101


def test_place_order_three_calls_produce_sequential_ids(spy_contract, temp_db):
    app = IBApp()
    app.nextValidId(10)
    app.placeOrder = MagicMock()

    for _ in range(3):
        place_order(app, spy_contract, market_order("BUY", 1))

    ids = [call[0][0] for call in app.placeOrder.call_args_list]
    assert ids == [10, 11, 12]


# ---------------------------------------------------------------------------
# orderStatus callback
# ---------------------------------------------------------------------------

def test_order_status_filled_does_not_raise(mock_app):
    # orderStatus currently only logs; verify it never raises
    from decimal import Decimal
    mock_app.orderStatus(
        order_id=1,
        status="Filled",
        filled=Decimal("100"),
        remaining=Decimal("0"),
        avg_fill_price=500.0,
        perm_id=12345,
        parent_id=0,
        last_fill_price=500.0,
        client_id=0,
        why_held="",
        mkt_cap_price=0.0,
    )


# ---------------------------------------------------------------------------
# reconcile_open_orders -- startup duplicate-order guard (DEPLOYMENT.md §6.1)
# ---------------------------------------------------------------------------

def test_reconcile_open_orders_returns_none_when_no_working_orders(app_with_id):
    app_with_id.reqOpenOrders = MagicMock(
        side_effect=lambda: app_with_id._open_order_end_event.set()
    )
    assert reconcile_open_orders(app_with_id, "SPY", timeout=1) is None


def test_reconcile_open_orders_returns_matching_working_order(app_with_id):
    def fake_req_open_orders():
        app_with_id.open_orders[7] = {
            "symbol": "SPY", "action": "BUY", "quantity": 65.0,
            "perm_id": 1717289105, "status": "PreSubmitted",
        }
        app_with_id._open_order_end_event.set()

    app_with_id.reqOpenOrders = MagicMock(side_effect=fake_req_open_orders)

    result = reconcile_open_orders(app_with_id, "SPY", timeout=1)

    assert result["action"] == "BUY"
    assert result["quantity"] == 65.0
    assert result["status"] == "PreSubmitted"


def test_reconcile_open_orders_ignores_other_symbols(app_with_id):
    def fake_req_open_orders():
        app_with_id.open_orders[7] = {
            "symbol": "QQQ", "action": "BUY", "quantity": 10.0,
            "perm_id": 1, "status": "Submitted",
        }
        app_with_id._open_order_end_event.set()

    app_with_id.reqOpenOrders = MagicMock(side_effect=fake_req_open_orders)

    assert reconcile_open_orders(app_with_id, "SPY", timeout=1) is None


def test_reconcile_open_orders_times_out_gracefully(app_with_id):
    # openOrderEnd never fires (e.g. a slow/stalled Gateway) -- must not hang
    # the engine's startup indefinitely or raise; treated as "no working orders."
    app_with_id.reqOpenOrders = MagicMock()
    assert reconcile_open_orders(app_with_id, "SPY", timeout=0.2) is None


# ---------------------------------------------------------------------------
# place_order: role/blocking/cancel_after_s/signal_id
# ---------------------------------------------------------------------------

def test_place_order_success_returns_full_placed_order(app_with_id, spy_contract, temp_db):
    app_with_id.clientId = 101
    result = place_order(app_with_id, spy_contract, market_order("BUY", 10))
    assert result.status == "submitted"
    assert result.db_id is not None
    assert result.ib_order_id == 1
    assert result.client_id == 101
    assert result.placed_at is not None


def test_place_order_persists_role_blocking_cancel_at(app_with_id, spy_contract, temp_db):
    import database.trading as tdb
    order = limit_order("SELL", 5, 500.0)
    result = place_order(app_with_id, spy_contract, order, role="reduce",
                         blocking=False, cancel_after_s=600)
    with tdb.get_connection() as conn:
        row = conn.execute(
            "SELECT role, blocking, cancel_at FROM orders WHERE id = ?", (result.db_id,)
        ).fetchone()
    assert row["role"] == "reduce"
    assert row["blocking"] == 0
    assert row["cancel_at"] is not None  # resolved from placed_at + cancel_after_s


def test_place_order_links_signal_id(app_with_id, spy_contract, temp_db):
    import database.trading as tdb
    sig_id = tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action="BUY", quantity=10)
    result = place_order(app_with_id, spy_contract, market_order("BUY", 10), signal_id=sig_id)
    with tdb.get_connection() as conn:
        row = conn.execute("SELECT signal_id FROM orders WHERE id = ?", (result.db_id,)).fetchone()
    assert row["signal_id"] == sig_id


# ---------------------------------------------------------------------------
# cancel_order / cancel_due_orders
# ---------------------------------------------------------------------------

def test_cancel_order_calls_cancelOrder_with_order_cancel(app_with_id):
    from ibapi.order_cancel import OrderCancel
    app_with_id.cancelOrder = MagicMock()
    cancel_order(app_with_id, 42)
    app_with_id.cancelOrder.assert_called_once()
    called_id, called_cancel = app_with_id.cancelOrder.call_args[0]
    assert called_id == 42
    assert isinstance(called_cancel, OrderCancel)


def test_cancel_due_orders_cancels_each_due_order(app_with_id, spy_contract, temp_db):
    app_with_id.clientId = 101
    app_with_id.cancelOrder = MagicMock()
    order = limit_order("BUY", 1, 100.0)
    result = place_order(app_with_id, spy_contract, order, cancel_after_s=-1)  # already due

    n = cancel_due_orders(app_with_id)

    assert n == 1
    app_with_id.cancelOrder.assert_called_once()
    called_id = app_with_id.cancelOrder.call_args[0][0]
    assert called_id == result.ib_order_id


def test_cancel_due_orders_skips_orders_not_yet_due(app_with_id, spy_contract, temp_db):
    app_with_id.clientId = 101
    app_with_id.cancelOrder = MagicMock()
    place_order(app_with_id, spy_contract, limit_order("BUY", 1, 100.0), cancel_after_s=3600)

    assert cancel_due_orders(app_with_id) == 0
    app_with_id.cancelOrder.assert_not_called()


def test_reconcile_open_orders_drops_stale_entries(app_with_id):
    # An entry that missed its terminal update must not survive reconciliation
    # and keep the working-order guard blocking the symbol.
    app_with_id.open_orders[12] = {
        "symbol": "SPY", "action": "SELL", "quantity": 10.0,
        "perm_id": 401301605, "status": "Submitted",
    }
    app_with_id.reqOpenOrders = MagicMock(
        side_effect=lambda: app_with_id._open_order_end_event.set()
    )

    assert reconcile_open_orders(app_with_id, "SPY", timeout=1) is None
    assert app_with_id.open_orders == {}
