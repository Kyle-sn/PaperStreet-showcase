"""
Tests for strategy/signal.py::OrderRequest's live-loop fields (role,
cancel_after_s, blocking).
"""

import pytest

from strategy.signal import OrderRequest, ROLES


def test_defaults_are_open_blocking_no_cancel():
    req = OrderRequest(action="BUY", quantity=10)
    assert req.role == "open"
    assert req.blocking is True
    assert req.cancel_after_s is None


def test_reduce_role_is_accepted():
    req = OrderRequest(action="SELL", quantity=10, role="reduce")
    assert req.role == "reduce"


def test_invalid_role_raises():
    with pytest.raises(ValueError, match="role"):
        OrderRequest(action="BUY", quantity=10, role="bogus")


def test_cancel_after_s_allowed_on_lmt():
    req = OrderRequest(action="BUY", quantity=10, order_type="LMT",
                       limit_price=100.0, cancel_after_s=600)
    assert req.cancel_after_s == 600


def test_cancel_after_s_rejected_on_mkt():
    with pytest.raises(ValueError, match="cancel_after_s"):
        OrderRequest(action="BUY", quantity=10, order_type="MKT", cancel_after_s=600)


def test_non_blocking_flag_is_stored():
    req = OrderRequest(action="BUY", quantity=1, blocking=False)
    assert req.blocking is False


def test_roles_tuple_contents():
    assert ROLES == ("open", "reduce")


def test_base_strategy_buy_sell_thread_new_fields():
    from strategy.base_strategy import BaseStrategy

    class Stub(BaseStrategy):
        name = "stub_for_signal_test"

    stub = Stub()
    stub.symbols = ["SPY"]
    order = stub.sell(5, role="reduce", blocking=False)
    assert order.role == "reduce"
    assert order.blocking is False

    limit_order = stub.buy(5, order_type="LMT", limit_price=100.0, cancel_after_s=60)
    assert limit_order.cancel_after_s == 60
