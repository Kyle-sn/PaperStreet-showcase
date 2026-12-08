"""
Tests for shared, persisted risk latches:
database/risk.py, risk/latch_store.py, and their wiring into
risk/rules.py::KillSwitchRule / DailyLossLimitRule.

temp_db fixture lives in tests/conftest.py (shared with test_database.py).
"""

import time

import pytest
from ibapi.contract import Contract

import risk.rules as rules_module
from database import risk as risk_db
from database.db import get_connection
from orders.order_types import market_order
from risk.account_state import AccountState
from risk.latch_store import DbLatchStore, InMemoryLatchStore, current_trading_date
from risk.rules import DailyLossLimitRule, KillSwitchRule


@pytest.fixture
def spy_contract():
    c = Contract()
    c.symbol = "SPY"
    c.secType = "STK"
    c.exchange = "SMART"
    c.currency = "USD"
    return c


def fresh_state(**overrides):
    base = dict(realized_pnl=0.0, unrealized_pnl=0.0, last_heartbeat=time.time(),
               last_connection_ok=time.time(), is_connected=True, positions={})
    base.update(overrides)
    return AccountState(**base)


class FailingStore:
    """A LatchStore whose read/write always raise, for fail-closed tests."""

    def read(self, name, *, account="", trading_date=""):
        raise RuntimeError("store unreachable")

    def write(self, name, tripped, reason, *, account="", trading_date="", actor="system"):
        raise RuntimeError("store unreachable")


class WriteFailingStore:
    """A LatchStore whose read always succeeds (clear) but whose write always
    raises -- isolates the persist-failure path from the read-failure path."""

    def read(self, name, *, account="", trading_date=""):
        return False

    def write(self, name, tripped, reason, *, account="", trading_date="", actor="system"):
        raise RuntimeError("store unreachable")


# ---------------------------------------------------------------------------
# database/risk.py
# ---------------------------------------------------------------------------

def test_get_latch_missing_returns_none(temp_db):
    assert risk_db.get_latch("kill_switch") is None


def test_set_latch_then_get_round_trips(temp_db):
    risk_db.set_latch("kill_switch", True, "manual halt", account="DU1", actor="kyle")
    row = risk_db.get_latch("kill_switch", account="DU1")
    assert row["tripped"] == 1
    assert row["reason"] == "manual halt"
    assert row["actor"] == "kyle"


def test_set_latch_scoped_by_trading_date(temp_db):
    risk_db.set_latch("daily_loss_limit", True, "breach", trading_date="2026-09-29")
    assert risk_db.get_latch("daily_loss_limit", trading_date="2026-09-29")["tripped"] == 1
    # A different date is a distinct, unwritten key.
    assert risk_db.get_latch("daily_loss_limit", trading_date="2026-09-30") is None


def test_set_latch_records_audit_event(temp_db):
    risk_db.set_latch("kill_switch", True, "halt", actor="kyle")
    risk_db.set_latch("kill_switch", False, "manual reset by kyle", actor="kyle")
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT event FROM risk_latch_events WHERE name = 'kill_switch' ORDER BY id"
        ).fetchall()
    assert [r["event"] for r in rows] == ["trip", "reset"]


def test_list_latches_returns_all_rows(temp_db):
    risk_db.set_latch("kill_switch", True, "halt", account="DU1")
    risk_db.set_latch("daily_loss_limit", True, "breach", account="DU1", trading_date="2026-09-29")
    names = sorted(row["name"] for row in risk_db.list_latches())
    assert names == ["daily_loss_limit", "kill_switch"]


# ---------------------------------------------------------------------------
# risk/latch_store.py
# ---------------------------------------------------------------------------

def test_current_trading_date_is_injectable():
    import datetime
    fixed = datetime.datetime(2026, 9, 29, 12, 0)
    assert current_trading_date(now_fn=lambda tz: fixed) == "2026-09-29"


def test_in_memory_latch_store_round_trips():
    store = InMemoryLatchStore()
    assert store.read("kill_switch") is False
    store.write("kill_switch", True, "halt")
    assert store.read("kill_switch") is True


def test_in_memory_latch_store_scopes_by_key():
    store = InMemoryLatchStore()
    store.write("kill_switch", True, "halt", account="DU1")
    assert store.read("kill_switch", account="DU1") is True
    assert store.read("kill_switch", account="DU2") is False


def test_db_latch_store_round_trips(temp_db):
    store = DbLatchStore()
    assert store.read("kill_switch", account="DU1") is False
    store.write("kill_switch", True, "halt", account="DU1", actor="kyle")
    assert store.read("kill_switch", account="DU1") is True


# ---------------------------------------------------------------------------
# KillSwitchRule + LatchStore
# ---------------------------------------------------------------------------

def test_kill_switch_persists_trip_to_store(spy_contract):
    store = InMemoryLatchStore()
    rule = KillSwitchRule(latch_store=store, account="DU1")
    rule.trip("test halt")
    assert store.read("kill_switch", account="DU1") is True


def test_kill_switch_shared_store_visible_to_second_process(spy_contract):
    """Two rule instances (simulating two engine processes) sharing one store:
    a trip in one is honored by the other's check(), which never locally
    tripped -- the point of a shared latch store."""
    store = InMemoryLatchStore()
    process_a = KillSwitchRule(latch_store=store, account="DU1")
    process_b = KillSwitchRule(latch_store=store, account="DU1")

    assert process_b.check(market_order("BUY", 1), spy_contract, fresh_state()).approved
    process_a.trip("reconciliation divergence")

    decision = process_b.check(market_order("BUY", 1), spy_contract, fresh_state())
    assert not decision.approved
    assert not process_b.tripped  # local flag never set on process_b


def test_kill_switch_reset_clears_shared_store(spy_contract):
    store = InMemoryLatchStore()
    process_a = KillSwitchRule(latch_store=store, account="DU1")
    process_b = KillSwitchRule(latch_store=store, account="DU1")
    process_a.trip("halt")
    process_a.reset()
    assert process_b.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_kill_switch_store_scoped_by_account(spy_contract):
    store = InMemoryLatchStore()
    rule_a = KillSwitchRule(latch_store=store, account="DU1")
    rule_b = KillSwitchRule(latch_store=store, account="DU2")
    rule_a.trip("halt DU1 only")
    assert rule_b.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_kill_switch_read_failure_fails_closed(spy_contract):
    rule = KillSwitchRule(latch_store=FailingStore())
    decision = rule.check(market_order("BUY", 1), spy_contract, fresh_state())
    assert not decision.approved
    assert decision.rule == "kill_switch"


def test_kill_switch_persist_failure_alerts_but_still_trips_locally(monkeypatch, spy_contract):
    alerts = []
    monkeypatch.setattr(rules_module, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    rule = KillSwitchRule(latch_store=WriteFailingStore())

    rule.trip("halt")

    assert rule.tripped  # local fail-safe flag still set despite the failed persist
    assert [kind for kind, _ in alerts] == ["latch_persist_failed"]
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_kill_switch_without_store_behaves_as_before(spy_contract):
    rule = KillSwitchRule()
    assert rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved
    rule.trip("halt")
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


# ---------------------------------------------------------------------------
# DailyLossLimitRule + LatchStore
# ---------------------------------------------------------------------------

def _rule(store=None, account="", loss_limit=-5_000, trading_date_fn=None):
    kwargs = dict(loss_limit=loss_limit, latch_store=store, account=account)
    if trading_date_fn is not None:
        kwargs["trading_date_fn"] = trading_date_fn
    return DailyLossLimitRule(**kwargs)


def test_loss_limit_persists_trip_to_store(spy_contract):
    store = InMemoryLatchStore()
    rule = _rule(store=store, account="DU1", trading_date_fn=lambda: "2026-09-29")
    breach = fresh_state(realized_pnl=-6_000.0)
    rule.check(market_order("BUY", 1), spy_contract, breach)
    assert store.read("daily_loss_limit", account="DU1", trading_date="2026-09-29") is True


def test_loss_limit_shared_store_visible_to_second_process(spy_contract):
    store = InMemoryLatchStore()
    same_date = lambda: "2026-09-29"
    process_a = _rule(store=store, account="DU1", trading_date_fn=same_date)
    process_b = _rule(store=store, account="DU1", trading_date_fn=same_date)

    process_a.check(market_order("BUY", 1), spy_contract, fresh_state(realized_pnl=-6_000.0))
    decision = process_b.check(market_order("BUY", 1), spy_contract, fresh_state())
    assert not decision.approved


def test_loss_limit_auto_expires_on_new_trading_date(spy_contract):
    """The critical Phase-3 property: yesterday's trip does not carry into a
    new ET trading date -- a new date is simply a fresh, untripped key."""
    store = InMemoryLatchStore()
    day = {"value": "2026-09-29"}
    rule = _rule(store=store, account="DU1", trading_date_fn=lambda: day["value"])

    rule.check(market_order("BUY", 1), spy_contract, fresh_state(realized_pnl=-6_000.0))
    assert not rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved

    day["value"] = "2026-09-30"
    assert rule.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_loss_limit_read_failure_fails_closed(spy_contract):
    rule = _rule(store=FailingStore(), trading_date_fn=lambda: "2026-09-29")
    decision = rule.check(market_order("BUY", 1), spy_contract, fresh_state())
    assert not decision.approved
    assert decision.rule == "daily_loss_limit"


def test_loss_limit_persist_failure_alerts_but_still_trips_locally(monkeypatch, spy_contract):
    alerts = []
    monkeypatch.setattr(rules_module, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    rule = _rule(store=WriteFailingStore(), trading_date_fn=lambda: "2026-09-29")

    breach = fresh_state(realized_pnl=-6_000.0)
    decision = rule.check(market_order("BUY", 1), spy_contract, breach)

    assert not decision.approved
    assert rule.tripped
    assert [kind for kind, _ in alerts] == ["latch_persist_failed"]


def test_loss_limit_reset_clears_shared_store(spy_contract):
    store = InMemoryLatchStore()
    same_date = lambda: "2026-09-29"
    process_a = _rule(store=store, account="DU1", trading_date_fn=same_date)
    process_b = _rule(store=store, account="DU1", trading_date_fn=same_date)

    process_a.check(market_order("BUY", 1), spy_contract, fresh_state(realized_pnl=-6_000.0))
    process_a.reset()

    assert process_b.check(market_order("BUY", 1), spy_contract, fresh_state()).approved


def test_loss_limit_without_store_behaves_as_before(spy_contract):
    rule = DailyLossLimitRule(loss_limit=-5_000)
    breach = fresh_state(realized_pnl=-6_000.0)
    assert not rule.check(market_order("BUY", 1), spy_contract, breach).approved
    recovered = fresh_state(realized_pnl=10_000.0)
    assert not rule.check(market_order("BUY", 1), spy_contract, recovered).approved
