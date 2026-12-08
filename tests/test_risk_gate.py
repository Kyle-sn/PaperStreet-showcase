"""
Tests for the pre-trade risk layer (risk/).

Each rule is exercised in isolation against a fabricated AccountState (no TWS,
no order handler), then the composed RiskGate and its integration with
orders/order_handler.py::place_order are covered.
"""

import time

import pytest
from unittest.mock import MagicMock
from ibapi.contract import Contract

import risk.gate
from orders.order_handler import place_order
from orders.order_types import market_order, limit_order
from risk.account_state import AccountState
from risk.gate import RiskConfig, RiskGate, build_risk_gate
from risk.rules import (
    ConnectionLivenessRule,
    DailyLossLimitRule,
    KillSwitchRule,
    OrderSizeRule,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def spy_contract():
    c = Contract()
    c.symbol = "SPY"
    c.secType = "STK"
    c.exchange = "SMART"
    c.currency = "USD"
    return c


def fresh_state(**overrides):
    """An AccountState that passes the liveness + loss-limit guards by default."""
    base = dict(
        realized_pnl=0.0,
        unrealized_pnl=0.0,
        last_heartbeat=time.time(),
        last_connection_ok=time.time(),
        is_connected=True,
        positions={},
    )
    base.update(overrides)
    return AccountState(**base)


# ---------------------------------------------------------------------------
# AccountState
# ---------------------------------------------------------------------------

def test_session_pnl_sums_components():
    assert fresh_state(realized_pnl=100.0, unrealized_pnl=-30.0).session_pnl == 70.0


def test_session_pnl_none_when_no_data():
    assert AccountState(realized_pnl=None, unrealized_pnl=None).session_pnl is None


def test_session_pnl_treats_missing_component_as_zero():
    assert AccountState(realized_pnl=None, unrealized_pnl=-50.0).session_pnl == -50.0


def test_reference_price_from_positions():
    state = fresh_state(positions={"SPY": {"market_price": 600.0}})
    assert state.reference_price("SPY") == 600.0
    assert state.reference_price("QQQ") is None


# ---------------------------------------------------------------------------
# OrderSizeRule
# ---------------------------------------------------------------------------

def test_order_size_under_share_cap_approves(spy_contract):
    rule = OrderSizeRule(max_shares=500)
    assert rule.check(market_order("BUY", 100), spy_contract, fresh_state()).approved


def test_order_size_over_share_cap_rejects(spy_contract):
    rule = OrderSizeRule(max_shares=500)
    decision = rule.check(market_order("BUY", 501), spy_contract, fresh_state())
    assert not decision.approved
    assert decision.rule == "order_size"


def test_order_size_notional_cap_uses_limit_price(spy_contract):
    rule = OrderSizeRule(max_shares=None, max_notional=50_000)
    # 100 * 600 = 60_000 > 50_000
    decision = rule.check(limit_order("BUY", 100, 600.0), spy_contract, fresh_state())
    assert not decision.approved


def test_order_size_notional_cap_uses_reference_price_for_market_order(spy_contract):
    rule = OrderSizeRule(max_shares=None, max_notional=50_000)
    state = fresh_state(positions={"SPY": {"market_price": 600.0}})
    decision = rule.check(market_order("SELL", 100), spy_contract, state)
    assert not decision.approved


def test_order_size_notional_not_enforced_when_no_price(spy_contract):
    # Market order, no held position -> no resolvable price -> cap skipped (not fail-closed).
    rule = OrderSizeRule(max_shares=None, max_notional=1.0)
    assert rule.check(market_order("BUY", 100), spy_contract, fresh_state()).approved


# ---------------------------------------------------------------------------
# KillSwitchRule
# ---------------------------------------------------------------------------

def test_kill_switch_off_approves(spy_contract):
    assert KillSwitchRule().check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_kill_switch_tripped_rejects(spy_contract):
    rule = KillSwitchRule()
    rule.trip("manual halt")
    decision = rule.check(market_order("BUY", 1), spy_contract, fresh_state())
    assert not decision.approved
    assert rule.tripped


def test_kill_switch_armed_at_construction(spy_contract):
    rule = KillSwitchRule(tripped=True)
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_kill_switch_reset(spy_contract):
    rule = KillSwitchRule(tripped=True)
    rule.reset()
    assert rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


# ---------------------------------------------------------------------------
# ConnectionLivenessRule
# ---------------------------------------------------------------------------

def test_liveness_fresh_heartbeat_approves(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    assert rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_liveness_stale_heartbeat_rejects(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = fresh_state(last_heartbeat=time.time() - 1000)
    decision = rule.check(market_order("BUY", 1), spy_contract, state)
    assert not decision.approved
    assert decision.rule == "connection_liveness"


def test_liveness_no_heartbeat_rejects(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state(last_heartbeat=None)).approved


def test_liveness_stale_probe_rejects_even_with_fresh_account_data(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = fresh_state(last_connection_ok=time.time() - 1000)
    decision = rule.check(market_order("BUY", 1), spy_contract, state)
    assert not decision.approved
    assert "probe" in decision.reason


def test_liveness_no_probe_reply_rejects(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state(last_connection_ok=None)).approved


def test_liveness_fresh_probe_does_not_mask_stale_account_data(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = fresh_state(last_heartbeat=time.time() - 1000)
    decision = rule.check(market_order("BUY", 1), spy_contract, state)
    assert not decision.approved
    assert "account data" in decision.reason


def test_liveness_disconnected_rejects(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state(is_connected=False)).approved


def test_liveness_now_fn_injectable(spy_contract):
    # Heartbeat at t=1000, "now" at t=1100, threshold 60 -> stale.
    rule = ConnectionLivenessRule(max_staleness_seconds=60, now_fn=lambda: 1100.0)
    state = fresh_state(last_heartbeat=1000.0)
    assert not rule.check(market_order("BUY", 1), spy_contract, state).approved


# ---------------------------------------------------------------------------
# DailyLossLimitRule
# ---------------------------------------------------------------------------

def test_loss_limit_above_limit_approves(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000)
    state = fresh_state(realized_pnl=-1_000.0, unrealized_pnl=-500.0)
    assert rule.check(market_order("BUY", 1), spy_contract, state).approved
    assert not rule.tripped


def test_loss_limit_breach_rejects_and_latches(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000)
    state = fresh_state(realized_pnl=-4_000.0, unrealized_pnl=-1_500.0)  # -5_500
    decision = rule.check(market_order("BUY", 1), spy_contract, state)
    assert not decision.approved
    assert rule.tripped


def test_loss_limit_stays_tripped_after_recovery(spy_contract):
    """The critical latching property: once tripped, a later heartbeat showing
    recovered PnL must NOT un-trip the breaker."""
    rule = DailyLossLimitRule(loss_limit=-5_000)
    rule.check(market_order("BUY", 1), spy_contract, fresh_state(realized_pnl=-6_000.0))
    assert rule.tripped
    # PnL has since recovered well into the black.
    recovered = fresh_state(realized_pnl=10_000.0)
    assert not rule.check(market_order("BUY", 1), spy_contract, recovered).approved
    assert rule.tripped


def test_loss_limit_reset(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000)
    rule.check(market_order("BUY", 1), spy_contract, fresh_state(realized_pnl=-6_000.0))
    rule.reset()
    assert not rule.tripped
    assert rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_loss_limit_approves_when_pnl_unavailable(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000)
    state = AccountState(realized_pnl=None, unrealized_pnl=None, last_heartbeat=time.time())
    assert rule.check(market_order("BUY", 1), spy_contract, state).approved


# ---------------------------------------------------------------------------
# RiskGate composition
# ---------------------------------------------------------------------------

def test_gate_approves_when_all_rules_pass(spy_contract):
    gate = build_risk_gate()
    assert gate.check(market_order("BUY", 100), spy_contract, fresh_state()).approved


def test_gate_first_rejection_wins(spy_contract):
    # Kill switch is first in order; even a size-violating order reports kill_switch.
    gate = build_risk_gate(RiskConfig(kill_switch_active=True, max_order_shares=1))
    decision = gate.check(market_order("BUY", 10_000), spy_contract, fresh_state())
    assert not decision.approved
    assert decision.rule == "kill_switch"


def test_gate_trip_kill_switch_halts(spy_contract):
    gate = build_risk_gate()
    assert gate.check(market_order("BUY", 100), spy_contract, fresh_state()).approved
    gate.trip_kill_switch("test halt")
    assert not gate.check(market_order("BUY", 100), spy_contract, fresh_state()).approved


def test_gate_trip_kill_switch_alerts(monkeypatch):
    alerts = []
    monkeypatch.setattr(risk.gate, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    gate = build_risk_gate()

    gate.trip_kill_switch("position reconciliation divergence for SPY")

    assert alerts == [("kill_switch", "position reconciliation divergence for SPY")]


def test_gate_trip_kill_switch_does_not_alert_if_no_kill_switch_rule(monkeypatch):
    alerts = []
    monkeypatch.setattr(risk.gate, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    gate = RiskGate([])  # no KillSwitchRule composed in

    gate.trip_kill_switch("unreachable")

    assert alerts == []


def test_gate_exposes_stateful_rules(spy_contract):
    gate = build_risk_gate()
    assert isinstance(gate.kill_switch, KillSwitchRule)
    assert isinstance(gate.loss_limit, DailyLossLimitRule)


def test_gate_loss_limit_latches_across_calls(spy_contract):
    gate = build_risk_gate(RiskConfig(daily_loss_limit=-5_000))
    breach = fresh_state(realized_pnl=-6_000.0)
    assert not gate.check(market_order("BUY", 1), spy_contract, breach).approved
    # Recovered PnL, still halted.
    assert not gate.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


# ---------------------------------------------------------------------------
# place_order integration
# ---------------------------------------------------------------------------

@pytest.fixture
def app_with_id(temp_db):
    # temp_db: place_order persists the order, which must not hit data/paperstreet.db
    from ib_app import IBApp
    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    return app


def test_place_order_submits_when_gate_approves(app_with_id, spy_contract):
    gate = build_risk_gate()
    db_id = place_order(app_with_id, spy_contract, market_order("BUY", 100),
                        risk_gate=gate, account_state=fresh_state())
    app_with_id.placeOrder.assert_called_once()
    assert db_id != -1


def test_place_order_blocks_when_gate_rejects(app_with_id, spy_contract):
    gate = build_risk_gate()
    gate.trip_kill_switch("test")
    result = place_order(app_with_id, spy_contract, market_order("BUY", 100),
                         risk_gate=gate, account_state=fresh_state())
    app_with_id.placeOrder.assert_not_called()
    assert result.status == "rejected"
    assert result.db_id is None


def test_place_order_rejection_does_not_consume_order_id(app_with_id, spy_contract):
    gate = build_risk_gate()
    gate.trip_kill_switch("test")
    before = app_with_id.nextOrderId
    place_order(app_with_id, spy_contract, market_order("BUY", 100),
                risk_gate=gate, account_state=fresh_state())
    assert app_with_id.nextOrderId == before  # id not burned on a rejected order


def test_place_order_without_gate_is_unchanged(app_with_id, spy_contract):
    # Back-compat: no risk_gate -> original behavior, order submitted.
    place_order(app_with_id, spy_contract, market_order("BUY", 100))
    app_with_id.placeOrder.assert_called_once()


# ---------------------------------------------------------------------------
# role="reduce": validation and the exit bypass
#
# A reduce is validated (ReduceValidationRule) before any rule may let it
# through a halt. Rules below that see role="reduce" therefore treat it as
# already validated; the gate-level matrix further down covers the mis-tagged
# cases end to end.
# ---------------------------------------------------------------------------

from risk.latch_store import InMemoryLatchStore
from risk.rules import ReduceValidationRule, position_from_account_state


class FailingStore:
    """A LatchStore whose read/write always raise."""

    def read(self, name, *, account="", trading_date=""):
        raise RuntimeError("store unreachable")

    def write(self, name, tripped, reason, *, account="", trading_date="", actor="system"):
        raise RuntimeError("store unreachable")


def long_state(qty=100.0, **overrides):
    return fresh_state(positions={"SPY": {"position": qty, "market_price": 600.0}}, **overrides)


def validator(working=0.0):
    """ReduceValidationRule reading position from AccountState and a fixed
    working-reduce quantity (no DB)."""
    return ReduceValidationRule(working_reduce_qty_fn=lambda contract, action: working)


# --- ReduceValidationRule ---------------------------------------------------

def test_validation_ignores_open_orders(spy_contract):
    # An open order is not a reduce claim; nothing to validate even when flat.
    assert validator().check(market_order("BUY", 1_000), spy_contract, fresh_state(),
                             role="open").approved


def test_validation_approves_sell_reducing_long(spy_contract):
    assert validator().check(market_order("SELL", 100), spy_contract, long_state(100),
                             role="reduce").approved


def test_validation_approves_buy_covering_short(spy_contract):
    assert validator().check(market_order("BUY", 40), spy_contract, long_state(-40),
                             role="reduce").approved


def test_validation_rejects_reduce_that_would_flip(spy_contract):
    decision = validator().check(market_order("SELL", 150), spy_contract, long_state(100),
                                 role="reduce")
    assert not decision.approved
    assert decision.rule == "reduce_validation"


def test_validation_rejects_reduce_in_same_direction_as_position(spy_contract):
    decision = validator().check(market_order("BUY", 10), spy_contract, long_state(100),
                                 role="reduce")
    assert not decision.approved
    assert decision.rule == "reduce_validation"


def test_validation_rejects_reduce_when_flat(spy_contract):
    decision = validator().check(market_order("SELL", 1), spy_contract, fresh_state(),
                                 role="reduce")
    assert not decision.approved


def test_validation_rejects_concurrent_reduces_summing_over_position(spy_contract):
    # 60 already working + 50 new = 110 > 100 held.
    decision = validator(working=60).check(market_order("SELL", 50), spy_contract,
                                           long_state(100), role="reduce")
    assert not decision.approved
    assert "60" in decision.reason


def test_validation_approves_concurrent_reduces_summing_to_position(spy_contract):
    assert validator(working=50).check(market_order("SELL", 50), spy_contract,
                                       long_state(100), role="reduce").approved


def test_validation_fails_closed_when_working_qty_unreadable(spy_contract):
    def boom(contract, action):
        raise RuntimeError("db down")
    rule = ReduceValidationRule(working_reduce_qty_fn=boom)
    assert not rule.check(market_order("SELL", 10), spy_contract, long_state(100),
                          role="reduce").approved


def test_validation_position_lookup_is_injectable(spy_contract):
    # The position key is the injected function's business (symbol today,
    # conId later): here it ignores AccountState entirely.
    rule = ReduceValidationRule(position_fn=lambda contract, state: -5.0,
                                working_reduce_qty_fn=lambda contract, action: 0.0)
    assert rule.check(market_order("BUY", 5), spy_contract, fresh_state(), role="reduce").approved
    assert not rule.check(market_order("SELL", 5), spy_contract, fresh_state(),
                          role="reduce").approved


def test_position_from_account_state_defaults_to_flat(spy_contract):
    assert position_from_account_state(spy_contract, fresh_state()) == 0.0
    assert position_from_account_state(spy_contract, None) == 0.0
    assert position_from_account_state(spy_contract, long_state(-3)) == -3.0


def test_validation_uses_last_known_position_when_heartbeat_stale(spy_contract):
    state = long_state(100, last_heartbeat=time.time() - 10_000)
    assert validator().check(market_order("SELL", 100), spy_contract, state,
                             role="reduce").approved


# --- KillSwitchRule ---------------------------------------------------------

def test_kill_switch_tripped_allows_reduce(spy_contract):
    rule = KillSwitchRule(tripped=True)
    assert not rule.check(market_order("BUY", 1), spy_contract, long_state(), role="open").approved
    assert rule.check(market_order("SELL", 1), spy_contract, long_state(), role="reduce").approved


def test_kill_switch_tripped_by_other_process_allows_reduce(spy_contract):
    store = InMemoryLatchStore()
    KillSwitchRule(latch_store=store, account="DU1").trip("halt")
    rule = KillSwitchRule(latch_store=store, account="DU1")
    assert not rule.check(market_order("BUY", 1), spy_contract, long_state()).approved
    assert rule.check(market_order("SELL", 1), spy_contract, long_state(), role="reduce").approved


def test_kill_switch_store_failure_fails_open_for_reduce_only(spy_contract):
    rule = KillSwitchRule(latch_store=FailingStore())
    assert not rule.check(market_order("BUY", 1), spy_contract, long_state(), role="open").approved
    assert rule.check(market_order("SELL", 1), spy_contract, long_state(), role="reduce").approved


# --- DailyLossLimitRule -----------------------------------------------------

def test_loss_limit_breach_on_reduce_trips_and_persists_but_allows(spy_contract):
    store = InMemoryLatchStore()
    rule = DailyLossLimitRule(loss_limit=-5_000, latch_store=store, account="DU1")
    breach = long_state(realized_pnl=-6_000.0)

    assert rule.check(market_order("SELL", 1), spy_contract, breach, role="reduce").approved
    assert rule.tripped
    # Persisted: a second process sees the trip and blocks its opens.
    other = DailyLossLimitRule(loss_limit=-5_000, latch_store=store, account="DU1")
    assert not other.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_loss_limit_latched_blocks_open_allows_reduce(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000)
    rule.check(market_order("BUY", 1), spy_contract, fresh_state(realized_pnl=-6_000.0))
    assert not rule.check(market_order("BUY", 1), spy_contract, long_state()).approved
    assert rule.check(market_order("SELL", 1), spy_contract, long_state(), role="reduce").approved


def test_loss_limit_store_failure_fails_open_for_reduce_only(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000, latch_store=FailingStore())
    assert not rule.check(market_order("BUY", 1), spy_contract, long_state()).approved
    assert rule.check(market_order("SELL", 1), spy_contract, long_state(), role="reduce").approved


def test_loss_limit_store_failure_on_reduce_still_evaluates_pnl(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000, latch_store=FailingStore())
    breach = long_state(realized_pnl=-6_000.0)
    assert rule.check(market_order("SELL", 1), spy_contract, breach, role="reduce").approved
    assert rule.tripped  # locally latched even though the persist failed


# --- ConnectionLivenessRule -------------------------------------------------

def test_liveness_stale_heartbeat_allows_reduce_with_warning(spy_contract, caplog):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = long_state(last_heartbeat=time.time() - 1000)
    assert not rule.check(market_order("BUY", 1), spy_contract, state).approved
    with caplog.at_level("WARNING", logger="risk.rules"):
        assert rule.check(market_order("SELL", 1), spy_contract, state, role="reduce").approved
    assert any("last-known position" in r.message for r in caplog.records)


def test_liveness_missing_heartbeat_allows_reduce(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = long_state(last_heartbeat=None)
    assert rule.check(market_order("SELL", 1), spy_contract, state, role="reduce").approved


def test_liveness_stale_probe_rejects_reduce(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = long_state(last_connection_ok=time.time() - 1000)
    assert not rule.check(market_order("SELL", 1), spy_contract, state, role="reduce").approved


def test_liveness_no_probe_rejects_reduce(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = long_state(last_connection_ok=None)
    assert not rule.check(market_order("SELL", 1), spy_contract, state, role="reduce").approved


def test_liveness_disconnected_rejects_reduce(spy_contract):
    rule = ConnectionLivenessRule(max_staleness_seconds=420)
    state = long_state(is_connected=False)
    assert not rule.check(market_order("SELL", 1), spy_contract, state, role="reduce").approved


# --- OrderSizeRule ----------------------------------------------------------

def test_order_size_cap_still_applies_to_reduce(spy_contract):
    rule = OrderSizeRule(max_shares=500)
    assert not rule.check(market_order("SELL", 600), spy_contract, long_state(1_000),
                          role="reduce").approved


# --- Gate matrix ------------------------------------------------------------
#
# Every halting condition x every order shape, through the composed gate.
# Position is long 100 SPY throughout.

def _gate_with(condition, working=0.0):
    store = FailingStore() if condition == "latch_store_failure" else None
    config = RiskConfig(
        kill_switch_active=(condition == "kill_switch"),
        daily_loss_limit=-5_000,
        latch_store=store,
    )
    gate = build_risk_gate(config, working_reduce_qty_fn=lambda contract, action: working)
    return gate


def _state_for(condition):
    overrides = {}
    if condition == "loss_limit":
        overrides["realized_pnl"] = -6_000.0
    if condition == "stale_heartbeat":
        overrides["last_heartbeat"] = time.time() - 10_000
    if condition == "stale_probe":
        overrides["last_connection_ok"] = time.time() - 10_000
    return long_state(100, **overrides)


CONDITIONS = ["none", "kill_switch", "loss_limit", "stale_heartbeat", "stale_probe",
              "latch_store_failure"]

# (action, qty, role, working reduce qty) per order shape
SHAPES = {
    "open": ("BUY", 10, "open", 0.0),
    "reduce": ("SELL", 100, "reduce", 0.0),
    "flip": ("SELL", 150, "reduce", 0.0),
    "concurrent_over": ("SELL", 50, "reduce", 60.0),
}

# condition -> shapes approved; everything else must be rejected.
EXPECTED_APPROVED = {
    "none": {"open", "reduce"},
    "kill_switch": {"reduce"},
    "loss_limit": {"reduce"},
    "stale_heartbeat": {"reduce"},
    "stale_probe": set(),
    "latch_store_failure": {"reduce"},
}


@pytest.mark.parametrize("condition", CONDITIONS)
@pytest.mark.parametrize("shape", list(SHAPES))
def test_gate_reduce_matrix(spy_contract, condition, shape):
    action, qty, role, working = SHAPES[shape]
    gate = _gate_with(condition, working=working)
    decision = gate.check(market_order(action, qty), spy_contract, _state_for(condition), role=role)
    assert decision.approved == (shape in EXPECTED_APPROVED[condition]), decision


@pytest.mark.parametrize("shape", ["flip", "concurrent_over"])
def test_gate_mis_tagged_reduce_rejected_by_validation(spy_contract, shape):
    action, qty, role, working = SHAPES[shape]
    gate = _gate_with("kill_switch", working=working)
    decision = gate.check(market_order(action, qty), spy_contract, _state_for("kill_switch"),
                          role=role)
    assert decision.rule == "reduce_validation"


def test_gate_loss_limit_breach_on_reduce_latches_for_later_opens(spy_contract):
    gate = _gate_with("none")
    breach = long_state(100, realized_pnl=-6_000.0)
    assert gate.check(market_order("SELL", 100), spy_contract, breach, role="reduce").approved
    assert not gate.check(market_order("BUY", 1), spy_contract, long_state(100)).approved


def test_gate_without_validator_treats_reduce_as_open(spy_contract):
    # No validator composed -> a reduce claim cannot be checked, so it gets no bypass.
    gate = RiskGate([KillSwitchRule(tripped=True)])
    assert not gate.check(market_order("SELL", 100), spy_contract, long_state(100),
                          role="reduce").approved


# --- Working-reduce quantity from the orders table --------------------------

def test_working_reduce_quantity_sums_non_terminal_same_side_reduces(temp_db):
    from database import trading as tdb
    a = tdb.save_order("SPY", "SELL", "MKT", 30, role="reduce", client_id=101)
    tdb.save_order("SPY", "SELL", "LMT", 20, role="reduce", client_id=102)   # other client counts
    tdb.save_order("SPY", "SELL", "MKT", 99, role="open", client_id=101)     # open: ignored
    tdb.save_order("SPY", "BUY", "MKT", 7, role="reduce", client_id=101)     # other side: ignored
    tdb.save_order("QQQ", "SELL", "MKT", 5, role="reduce", client_id=101)    # other symbol: ignored
    done = tdb.save_order("SPY", "SELL", "MKT", 40, role="reduce", client_id=101)
    tdb.update_order_status(done, "Filled", filled_quantity=40, remaining_quantity=0)
    # Partially filled: only the unfilled remainder still claims the position.
    tdb.update_order_status(a, "Submitted", filled_quantity=10, remaining_quantity=20)

    assert tdb.get_working_reduce_quantity("SPY", "SELL") == 40.0


def test_working_reduce_quantity_null_remaining_falls_back_to_unfilled(temp_db):
    from database import trading as tdb
    oid = tdb.save_order("SPY", "SELL", "MKT", 30, role="reduce")
    tdb.update_order_status(oid, "Submitted", filled_quantity=5, remaining_quantity=None)
    assert tdb.get_working_reduce_quantity("SPY", "SELL") == 25.0


# --- place_order threads role -----------------------------------------------

def test_place_order_threads_reduce_role_through_tripped_gate(temp_db, app_with_id, spy_contract):
    gate = build_risk_gate()
    gate.trip_kill_switch("test")
    result = place_order(app_with_id, spy_contract, market_order("SELL", 100),
                         risk_gate=gate, account_state=long_state(100), role="reduce")
    assert result.status == "submitted"
    app_with_id.placeOrder.assert_called_once()


def test_place_order_second_reduce_over_position_rejected(temp_db, app_with_id, spy_contract):
    # The first reduce is persisted as working, so it counts against the second.
    gate = build_risk_gate()
    gate.trip_kill_switch("test")
    first = place_order(app_with_id, spy_contract, market_order("SELL", 60),
                        risk_gate=gate, account_state=long_state(100), role="reduce")
    second = place_order(app_with_id, spy_contract, market_order("SELL", 60),
                         risk_gate=gate, account_state=long_state(100), role="reduce")
    assert first.status == "submitted"
    assert second.status == "rejected"
