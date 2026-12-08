"""
Tests for orders/order_types.py factory functions.

All factories must return a configured ibapi.Order instance with the correct
fields set. No IB connection is required.
"""

import pytest
from ibapi.order import Order

from orders.order_types import market_order, limit_order


# ---------------------------------------------------------------------------
# Return type — all factories must return Order instances
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("factory, args", [
    (market_order, ("BUY", 10)),
    (limit_order, ("BUY", 10, 100.0)),
])
def test_all_factories_return_order_instance(factory, args):
    result = factory(*args)
    assert isinstance(result, Order)


# ---------------------------------------------------------------------------
# market_order
# ---------------------------------------------------------------------------

def test_market_order_action():
    assert market_order("BUY", 100).action == "BUY"


def test_market_order_type():
    assert market_order("BUY", 100).orderType == "MKT"


def test_market_order_quantity():
    assert market_order("BUY", 100).totalQuantity == 100


def test_market_order_tif():
    assert market_order("BUY", 100).tif == "DAY"


def test_market_order_sell():
    order = market_order("SELL", 50)
    assert order.action == "SELL"
    assert order.totalQuantity == 50


# ---------------------------------------------------------------------------
# limit_order
# ---------------------------------------------------------------------------

def test_limit_order_type():
    assert limit_order("BUY", 50, 150.00).orderType == "LMT"


def test_limit_order_price():
    assert limit_order("SELL", 50, 150.00).lmtPrice == 150.00


def test_limit_order_quantity():
    assert limit_order("BUY", 50, 150.00).totalQuantity == 50


def test_limit_order_tif():
    assert limit_order("BUY", 50, 150.00).tif == "DAY"


# ---------------------------------------------------------------------------
# Negative quantity — documents current (unvalidated) behavior
# ---------------------------------------------------------------------------

def test_market_order_negative_quantity_not_rejected():
    # Currently no validation: negative qty is accepted as-is.
    # This test documents the gap and will fail once validation is added.
    order = market_order("BUY", -5)
    assert order.totalQuantity == -5


def test_limit_order_negative_quantity_not_rejected():
    order = limit_order("SELL", -10, 100.0)
    assert order.totalQuantity == -10
