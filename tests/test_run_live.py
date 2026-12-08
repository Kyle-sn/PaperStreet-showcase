"""
Tests for run_live.py's connection-loss recovery (DEPLOYMENT.md §6.2).

No real TWS/Gateway connection: session and order_app are simple fakes with
controllable is_connected/isConnected() state, and sleep_fn is injected so
tests run instantly rather than actually backing off.
"""

from unittest.mock import MagicMock

import pandas as pd
import pytest

import run_live
from database import db as db_module
from database import market_data as _mdb
from database import trading as _tdb
from ib_app import IBApp
from market_data.bar_feed import BarFeed
from run_live import (
    RECONNECT_BACKOFF_SECONDS,
    alert_persist_failures,
    enforce_paper_guard,
    handle_resync_flags,
    load_instance_config,
    reconnect_with_backoff,
)
from strategy.base_strategy import BaseStrategy
from strategy.signal import OrderRequest
from utils.connection_constants import ACCOUNT_NUMBER
from utils.engine_config import ConfigError

# strategy/__init__.py registers this as a real strategy (see
# strategy/benchmarks.py); used below as a stand-in `strategy = "..."` value
# so config files are valid without any test-local registration.
REGISTERED_STRATEGY = "buy_and_hold"


def _write_config(tmp_path, name, body):
    path = tmp_path / f"{name}.toml"
    path.write_text(body)
    return path


class FakeSession:
    def __init__(self, connected=True):
        self.is_connected = connected
        self.reconnect_calls = 0

    def reconnect(self):
        self.reconnect_calls += 1
        self.is_connected = True


class FakeOrderApp:
    def __init__(self, connected=True):
        self._connected = connected

    def isConnected(self):
        return self._connected


def _recording_sleep(delays):
    def _sleep(seconds):
        delays.append(seconds)
    return _sleep


def test_returns_immediately_when_already_connected():
    session = FakeSession(connected=True)
    order_app = FakeOrderApp(connected=True)
    delays = []

    result = reconnect_with_backoff(session, order_app, sleep_fn=_recording_sleep(delays))

    assert result is order_app
    assert delays == []
    assert session.reconnect_calls == 0


def test_reconnects_session_when_only_session_is_down():
    session = FakeSession(connected=False)
    order_app = FakeOrderApp(connected=True)
    delays = []

    result = reconnect_with_backoff(session, order_app, sleep_fn=_recording_sleep(delays))

    assert result is order_app
    assert session.reconnect_calls == 1
    assert session.is_connected is True
    assert delays == [RECONNECT_BACKOFF_SECONDS[0]]


def test_replaces_order_app_when_only_orders_connection_is_down():
    session = FakeSession(connected=True)
    dead_order_app = FakeOrderApp(connected=False)
    fresh_order_app = FakeOrderApp(connected=True)
    delays = []

    result = reconnect_with_backoff(
        session, dead_order_app,
        connect_orders_fn=lambda: fresh_order_app,
        sleep_fn=_recording_sleep(delays),
    )

    assert result is fresh_order_app
    assert session.reconnect_calls == 0
    assert delays == [RECONNECT_BACKOFF_SECONDS[0]]


def test_backoff_increases_then_holds_at_the_last_value():
    # Both fail to reconnect for several attempts (reconnect()/connect_orders_fn
    # keep raising) before finally succeeding, so the delay schedule is exercised
    # past its length.
    session = FakeSession(connected=False)
    calls = {"n": 0}
    attempts_before_success = len(RECONNECT_BACKOFF_SECONDS) + 1

    def flaky_reconnect():
        calls["n"] += 1
        if calls["n"] < attempts_before_success:
            raise ConnectionError("still down")
        session.is_connected = True

    session.reconnect = flaky_reconnect
    order_app = FakeOrderApp(connected=True)
    delays = []

    reconnect_with_backoff(session, order_app, sleep_fn=_recording_sleep(delays))

    expected = [
        RECONNECT_BACKOFF_SECONDS[min(i, len(RECONNECT_BACKOFF_SECONDS) - 1)]
        for i in range(attempts_before_success)
    ]
    assert delays == expected
    assert delays[-1] == RECONNECT_BACKOFF_SECONDS[-1]


def test_a_failed_reconnect_attempt_does_not_raise():
    session = FakeSession(connected=False)
    order_app = FakeOrderApp(connected=True)
    delays = []

    # Fails on the first attempt (must not crash the caller), succeeds on
    # the second so the test terminates.
    attempts = {"n": 0}

    def reconnect_then_succeed():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("refused")
        session.is_connected = True

    session.reconnect = reconnect_then_succeed

    result = reconnect_with_backoff(session, order_app, sleep_fn=_recording_sleep(delays))

    assert result is order_app
    assert attempts["n"] == 2
    assert delays == [RECONNECT_BACKOFF_SECONDS[0], RECONNECT_BACKOFF_SECONDS[1]]


# ---------------------------------------------------------------------------
# reconnect_with_backoff: stuck-reconnect alerting (DEPLOYMENT.md 7.3)
# ---------------------------------------------------------------------------

def test_no_alert_for_a_transient_blip_that_clears_before_max_backoff(monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert", lambda kind, msg: alerts.append((kind, msg)))

    session = FakeSession(connected=False)
    calls = {"n": 0}

    def reconnect_then_succeed():
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("refused")
        session.is_connected = True

    session.reconnect = reconnect_then_succeed
    order_app = FakeOrderApp(connected=True)

    reconnect_with_backoff(session, order_app, sleep_fn=_recording_sleep([]))

    assert alerts == []


def test_alerts_once_reconnect_gets_stuck_at_max_backoff(monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert", lambda kind, msg: alerts.append((kind, msg)))

    session = FakeSession(connected=False)
    # Never succeeds within the first max_backoff_index+2 attempts, so the
    # loop holds at max backoff for a couple of iterations before recovering.
    max_backoff_index = len(RECONNECT_BACKOFF_SECONDS) - 1
    attempts_before_success = max_backoff_index + 3
    calls = {"n": 0}

    def flaky_reconnect():
        calls["n"] += 1
        if calls["n"] < attempts_before_success:
            raise ConnectionError("still down")
        session.is_connected = True

    session.reconnect = flaky_reconnect
    order_app = FakeOrderApp(connected=True)

    reconnect_with_backoff(session, order_app, sleep_fn=_recording_sleep([]))

    assert [kind for kind, _ in alerts] == ["reconnect_stuck"]


# ---------------------------------------------------------------------------
# alert_persist_failures / handle_resync_flags
# ---------------------------------------------------------------------------

def test_alert_persist_failures_empty_list_sends_nothing(monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    alert_persist_failures([], "session")
    assert alerts == []


def test_alert_persist_failures_lock_error_sends_sqlite_busy(monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    alert_persist_failures([{"kind": "order", "error": "locked", "locked": True}], "orders")
    assert [kind for kind, _ in alerts] == ["sqlite_busy"]


def test_alert_persist_failures_non_lock_error_sends_db_write_failed(monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    alert_persist_failures([{"kind": "position", "error": "boom", "locked": False}], "session")
    assert [kind for kind, _ in alerts] == ["db_write_failed"]
    assert "position" in alerts[0][1]


def test_alert_persist_failures_mixed_sends_both_kinds(monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert", lambda kind, msg: alerts.append((kind, msg)))
    alert_persist_failures(
        [
            {"kind": "order", "error": "locked", "locked": True},
            {"kind": "account", "error": "boom", "locked": False},
        ],
        "session",
    )
    assert sorted(kind for kind, _ in alerts) == ["db_write_failed", "sqlite_busy"]


class FakeOrderAppWithResync:
    def __init__(self, resync_orders=False, resync_executions=False):
        self.resync_orders = resync_orders
        self.resync_executions = resync_executions
        self.open_orders_requested = 0
        self.executions_requested = 0

    def reqOpenOrders(self):
        self.open_orders_requested += 1

    def reqExecutions(self, req_id, execution_filter):
        self.executions_requested += 1


def test_handle_resync_flags_noop_when_no_flags_set():
    order_app = FakeOrderAppWithResync()
    handle_resync_flags(order_app)
    assert order_app.open_orders_requested == 0
    assert order_app.executions_requested == 0


def test_handle_resync_flags_requests_open_orders_and_clears_flag():
    order_app = FakeOrderAppWithResync(resync_orders=True)
    handle_resync_flags(order_app)
    assert order_app.open_orders_requested == 1
    assert order_app.resync_orders is False


def test_handle_resync_flags_requests_executions_and_clears_flag():
    order_app = FakeOrderAppWithResync(resync_executions=True)
    handle_resync_flags(order_app)
    assert order_app.executions_requested == 1
    assert order_app.resync_executions is False


def test_handle_resync_flags_handles_both_flags_together():
    order_app = FakeOrderAppWithResync(resync_orders=True, resync_executions=True)
    handle_resync_flags(order_app)
    assert order_app.open_orders_requested == 1
    assert order_app.executions_requested == 1
    assert order_app.resync_orders is False
    assert order_app.resync_executions is False


# ---------------------------------------------------------------------------
# load_instance_config
# ---------------------------------------------------------------------------

def test_load_instance_config_returns_matching_instance(tmp_path):
    _write_config(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
""")
    config = load_instance_config("spy_bench", tmp_path)
    assert config.instance == "spy_bench"
    assert config.symbols == ["SPY"]


def test_load_instance_config_missing_instance_raises(tmp_path):
    with pytest.raises(ConfigError, match="No config found"):
        load_instance_config("does_not_exist", tmp_path)


def test_load_instance_config_disabled_instance_raises(tmp_path):
    _write_config(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
enabled = false
""")
    with pytest.raises(ConfigError, match="disabled"):
        load_instance_config("spy_bench", tmp_path)


def test_load_instance_config_multi_symbol_raises(tmp_path):
    _write_config(tmp_path, "multi", f"""
instance = "multi"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY", "QQQ"]
session_client_id = 5001
orders_client_id = 101
""")
    with pytest.raises(ConfigError, match="multi-symbol"):
        load_instance_config("multi", tmp_path)


def test_load_instance_config_accepts_intraday_bar_size(tmp_path):
    # Intraday bar_size is supported as long as it's one of BAR_SECONDS's
    # keys.
    _write_config(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
bar_size = "5 mins"
""")
    config = load_instance_config("spy_bench", tmp_path)
    assert config.bar_size == "5 mins"


def test_load_instance_config_unsupported_bar_size_raises(tmp_path):
    _write_config(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
bar_size = "2 mins"
""")
    with pytest.raises(ConfigError, match="bar_size"):
        load_instance_config("spy_bench", tmp_path)


def test_load_instance_config_validates_all_configs_in_directory(tmp_path):
    # A sibling config claiming the same symbol should fail validation even
    # though it's not the instance being loaded.
    _write_config(tmp_path, "a", f"""
instance = "a"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
""")
    _write_config(tmp_path, "b", f"""
instance = "b"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5002
orders_client_id = 102
""")
    with pytest.raises(ConfigError, match="claimed by both"):
        load_instance_config("a", tmp_path)


# ---------------------------------------------------------------------------
# enforce_paper_guard (canary-only)
# ---------------------------------------------------------------------------

def _canary_config(**overrides):
    from utils.engine_config import StrategyConfig
    fields = dict(
        instance="canary_metronome",
        strategy=REGISTERED_STRATEGY,
        symbols=["SPY"],
        session_client_id=5001,
        orders_client_id=101,
        path="canary_metronome.toml",
        paper_only=True,
    )
    fields.update(overrides)
    return StrategyConfig(**fields)


def test_enforce_paper_guard_skips_non_canary_instances():
    from utils.engine_config import StrategyConfig
    config = StrategyConfig(
        instance="spy_bench", strategy=REGISTERED_STRATEGY, symbols=["SPY"],
        session_client_id=5001, orders_client_id=101, path="spy_bench.toml",
        paper_only=False,
    )
    enforce_paper_guard(config, account_ids=[])  # should not raise


def test_enforce_paper_guard_rejects_canary_without_paper_only():
    config = _canary_config(paper_only=False)
    with pytest.raises(ConfigError, match="paper_only = true"):
        enforce_paper_guard(config, account_ids=[ACCOUNT_NUMBER])


def test_enforce_paper_guard_rejects_when_account_not_reported():
    config = _canary_config()
    with pytest.raises(ConfigError, match="paper guard refused"):
        enforce_paper_guard(config, account_ids=[])


def test_enforce_paper_guard_rejects_non_paper_account_prefix(monkeypatch):
    monkeypatch.setattr(run_live, "ACCOUNT_NUMBER", "U1234567")
    config = _canary_config()
    with pytest.raises(ConfigError, match="paper guard refused"):
        enforce_paper_guard(config, account_ids=["U1234567"])


def test_enforce_paper_guard_passes_for_confirmed_paper_account():
    config = _canary_config()
    enforce_paper_guard(config, account_ids=[ACCOUNT_NUMBER])  # should not raise


# ---------------------------------------------------------------------------
# _has_working_order / execute_trade
# ---------------------------------------------------------------------------

class FakeWorkingOrderApp:
    """Minimal order-connection stand-in: only what _has_working_order reads."""

    def __init__(self, open_orders=None):
        self.open_orders = open_orders or {}


def test_has_working_order_true_from_db(temp_db):
    _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                    strategy_name="s", client_id=101)
    assert run_live._has_working_order(FakeWorkingOrderApp(), "SPY", "s", 101) is True


def test_has_working_order_false_when_nothing_working(temp_db):
    assert run_live._has_working_order(FakeWorkingOrderApp(), "SPY", "s", 101) is False


def test_has_working_order_true_from_in_memory_open_orders_fallback(temp_db):
    # Belt-and-suspenders: a dropped DB write must not open a duplicate-order
    # gap as long as this connection's own open_orders view still has it.
    order_app = FakeWorkingOrderApp({7: {"symbol": "SPY", "status": "PreSubmitted"}})
    assert run_live._has_working_order(order_app, "SPY", "s", 101) is True


def test_has_working_order_ignores_terminal_in_memory_orders(temp_db):
    order_app = FakeWorkingOrderApp({7: {"symbol": "SPY", "status": "Filled"}})
    assert run_live._has_working_order(order_app, "SPY", "s", 101) is False


def test_execute_trade_suppressed_by_working_order_marks_signal(temp_db, make_contract):
    _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                    strategy_name="s", client_id=101)
    sig_id = _tdb.save_signal(strategy_name="s", symbol="SPY", action="BUY", quantity=5)
    signal = OrderRequest(action="BUY", quantity=5, symbol="SPY", strategy="s")

    result = run_live.execute_trade(signal, FakeWorkingOrderApp(), make_contract("SPY"), "s", 101,
                                    signal_id=sig_id)

    assert result is None
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT suppressed_reason, executed FROM strategy_signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["suppressed_reason"] == "blocking_order_open"
    assert row["executed"] == 0


def test_execute_trade_non_blocking_signal_ignores_working_order(temp_db, make_contract):
    _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                    strategy_name="s", client_id=101)
    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    app.clientId = 101
    signal = OrderRequest(action="BUY", quantity=1, symbol="SPY", strategy="s", blocking=False)

    result = run_live.execute_trade(signal, app, make_contract("SPY"), "s", 101)

    assert result.status == "submitted"
    app.placeOrder.assert_called_once()


def test_execute_trade_reduce_role_bypasses_working_order_guard(temp_db, make_contract):
    # A flatten/exit signal is blocking=True by default (BaseStrategy.sell()/
    # buy()'s own default) -- role, not blocking, is what must exempt it from
    # the guard -- otherwise a still-open passive order silently swallows a
    # strategy's own attempt to flatten out from under it.
    _tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                    strategy_name="s", client_id=101)
    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    app.clientId = 101
    signal = OrderRequest(action="SELL", quantity=10, symbol="SPY", strategy="s", role="reduce")

    result = run_live.execute_trade(signal, app, make_contract("SPY"), "s", 101)

    assert result.status == "submitted"
    app.placeOrder.assert_called_once()


def test_execute_trade_success_marks_signal_executed(temp_db, make_contract):
    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    app.clientId = 101
    sig_id = _tdb.save_signal(strategy_name="s", symbol="SPY", action="BUY", quantity=5)
    signal = OrderRequest(action="BUY", quantity=5, symbol="SPY", strategy="s")

    result = run_live.execute_trade(signal, app, make_contract("SPY"), "s", 101, signal_id=sig_id)

    assert result.status == "submitted"
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT executed, order_id FROM strategy_signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["executed"] == 1
    assert row["order_id"] == result.db_id


def test_execute_trade_risk_gate_rejection_marks_signal_suppressed(temp_db, make_contract):
    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    sig_id = _tdb.save_signal(strategy_name="s", symbol="SPY", action="BUY", quantity=5)
    signal = OrderRequest(action="BUY", quantity=5, symbol="SPY", strategy="s")

    class RejectingGate:
        def check(self, order, contract, account_state, role="open"):
            from risk.rules import RiskDecision
            return RiskDecision.reject("kill_switch", "halted")

    result = run_live.execute_trade(signal, app, make_contract("SPY"), "s", 101,
                                    risk_gate=RejectingGate(), signal_id=sig_id)

    assert result.status == "rejected"
    app.placeOrder.assert_not_called()
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT suppressed_reason FROM strategy_signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["suppressed_reason"] == "risk_gate_rejected"


# ---------------------------------------------------------------------------
# process_bar (signal ledger)
# ---------------------------------------------------------------------------

class FakeAccountSession:
    """Fake research.session.Session for process_bar tests -- distinct from
    the reconnect-focused FakeSession above (that one models is_connected/
    reconnect(); this one models the account/position accessors AccountState
    and process_bar actually read)."""

    def __init__(self, position=0.0):
        self._position = position
        self.is_connected = True

    def get_position(self, symbol):
        return self._position

    def get_realized_pnl(self):
        return 0.0

    def get_unrealized_pnl(self):
        return 0.0

    def get_last_heartbeat(self):
        return 1.0

    def get_last_connection_ok(self):
        return 1.0

    def get_all_positions(self):
        return {}


def _bar(close=100.0, dt="2026-01-01"):
    return {"datetime": dt, "open": close, "high": close, "low": close, "close": close, "volume": 1000}


def test_process_bar_writes_noop_row_when_strategy_emits_nothing(temp_db, make_contract):
    class NoopStrategy(BaseStrategy):
        name = "noop_test"

        def on_bar(self, bar, position=0.0):
            return None

    strat = NoopStrategy()
    strat.symbols = ["SPY"]

    run_live.process_bar(strat, _bar(), FakeAccountSession(), FakeWorkingOrderApp(), make_contract("SPY"),
                         None, "SPY", "spy_bench", 101, "noop_test")

    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT action, instance, client_id FROM strategy_signals WHERE strategy_name = 'noop_test'"
        ).fetchone()
    assert row["action"] is None
    assert row["instance"] == "spy_bench"
    assert row["client_id"] == 101


def test_process_bar_emits_signal_and_links_order_on_fill(temp_db, make_contract):
    class AlwaysBuyStrategy(BaseStrategy):
        name = "always_buy_test"

        def on_bar(self, bar, position=0.0):
            return None if position > 0 else self.buy(1)

    strat = AlwaysBuyStrategy()
    strat.symbols = ["SPY"]

    app = IBApp()
    app.nextValidId(1)
    app.placeOrder = MagicMock()
    app.clientId = 101

    run_live.process_bar(strat, _bar(), FakeAccountSession(position=0.0), app, make_contract("SPY"),
                         None, "SPY", "spy_bench", 101, "always_buy_test")

    app.placeOrder.assert_called_once()
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT action, executed, order_id FROM strategy_signals "
            "WHERE strategy_name = 'always_buy_test'"
        ).fetchone()
    assert row["action"] == "BUY"
    assert row["executed"] == 1
    assert row["order_id"] is not None


def test_process_bar_strips_bar_end_before_reaching_strategy(temp_db, make_contract):
    seen_bars = []

    class RecordingStrategy(BaseStrategy):
        name = "recording_test"

        def on_bar(self, bar, position=0.0):
            seen_bars.append(bar)
            return None

    strat = RecordingStrategy()
    strat.symbols = ["SPY"]
    bar = _bar()
    bar["bar_end"] = pd.Timestamp("2026-01-01 09:35:00", tz="UTC")

    run_live.process_bar(strat, bar, FakeAccountSession(), FakeWorkingOrderApp(), make_contract("SPY"),
                         None, "SPY", "spy_bench", 101, "recording_test")

    assert "bar_end" not in seen_bars[0]
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT bar_end FROM strategy_signals WHERE strategy_name = 'recording_test'"
        ).fetchone()
    assert row["bar_end"] == str(bar["bar_end"])


# ---------------------------------------------------------------------------
# warm_up_strategy
# ---------------------------------------------------------------------------

def test_warm_up_strategy_replays_cached_bars_and_advances_cursor(temp_db):
    class CountingStrategy(BaseStrategy):
        name = "counting_test"
        warmup_bars = 3

        def __init__(self):
            self.seen = 0

        def on_bar(self, bar, position=0.0):
            self.seen += 1
            return None

    strat = CountingStrategy()
    strat.symbols = ["SPY"]

    bars = [
        {"datetime": pd.Timestamp(f"2026-01-01 09:{m:02d}:00", tz="UTC"),
         "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}
        for m in (30, 35, 40)
    ]
    _mdb.upsert_bars("SPY", bars, bar_size="5 mins")

    class ExplodingMarketData:
        def get_intraday_bars(self, *a, **kw):
            raise AssertionError("cache already has enough bars; should not top up")

    feed = BarFeed(ExplodingMarketData(), "SPY", bar_size="5 mins")
    run_live.warm_up_strategy(strat, feed, "SPY")

    assert strat.seen == 3
    assert feed.cursor == pd.Timestamp("2026-01-01 09:45:00", tz="UTC")


# ---------------------------------------------------------------------------
# run_eod_invariant_checks
# ---------------------------------------------------------------------------

class FakeEodMarketData:
    def __init__(self):
        self.intraday_calls = []

    def get_intraday_bars(self, symbol, bar_size, duration, what_to_show):
        self.intraday_calls.append((symbol, bar_size, duration, what_to_show))


class FakeEodSession:
    """Fake research.session.Session for run_eod_invariant_checks tests --
    only the two accessors it actually reads."""

    def __init__(self, position=0.0):
        self._position = position
        self.market_data = FakeEodMarketData()

    def get_position(self, symbol):
        return self._position


def _patch_eod_resync(monkeypatch):
    monkeypatch.setattr(run_live, "reconcile_open_orders", lambda app, symbol: None)
    monkeypatch.setattr(run_live, "request_executions", lambda app: None)


def test_run_eod_invariant_checks_ok_sends_no_alert(temp_db, monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert",
                        lambda kind, msg, min_interval_s=300.0: alerts.append((kind, msg, min_interval_s)))
    _patch_eod_resync(monkeypatch)

    session = FakeEodSession(position=0.0)  # flat, matching the expected EOD position

    result = run_live.run_eod_invariant_checks(
        session, object(), "buy_and_hold", "SPY", "spy_bench", 101, "1 day",
        sleep_fn=lambda s: None,
    )

    assert result.ok
    assert alerts == []
    assert session.market_data.intraday_calls == [("SPY", "1 day", "2 D", "TRADES")]


def test_run_eod_invariant_checks_failure_sends_one_consolidated_alert(temp_db, monkeypatch):
    alerts = []
    monkeypatch.setattr(run_live, "send_alert",
                        lambda kind, msg, min_interval_s=300.0: alerts.append((kind, msg, min_interval_s)))
    _patch_eod_resync(monkeypatch)

    session = FakeEodSession(position=10.0)  # not flat -- expected EOD position is 0

    result = run_live.run_eod_invariant_checks(
        session, object(), "buy_and_hold", "SPY", "spy_bench", 101, "1 day",
        sleep_fn=lambda s: None,
    )

    assert not result.ok
    assert len(alerts) == 1
    kind, msg, min_interval_s = alerts[0]
    assert kind == "eod_invariants"
    assert min_interval_s == 0
    assert "10.0" in msg


def test_run_eod_invariant_checks_sleeps_for_the_executions_grace_period(temp_db, monkeypatch):
    _patch_eod_resync(monkeypatch)
    sleeps = []

    run_live.run_eod_invariant_checks(
        FakeEodSession(), object(), "buy_and_hold", "SPY", "spy_bench", 101, "1 day",
        executions_grace_s=3.0, sleep_fn=sleeps.append,
    )

    assert sleeps == [3.0]


def test_warm_up_strategy_seeds_cursor_via_live_poll_when_warmup_bars_zero(temp_db):
    # A strategy with no indicators (warmup_bars=0, e.g. canary_metronome)
    # must still get bar_feed.cursor seeded on start; left at None, the live
    # loop's first poll would replay the *entire* multi-day trailing window
    # as newly-completed bars, placing a real order for every historical
    # action point.
    class NoWarmupStrategy(BaseStrategy):
        name = "no_warmup_test"

        def __init__(self):
            self.calls = 0

        def on_bar(self, bar, position=0.0):
            self.calls += 1
            return None

    strat = NoWarmupStrategy()
    strat.symbols = ["SPY"]

    pre_existing_bars = pd.DataFrame({
        "open": [1.0, 1.0], "high": [1.0, 1.0], "low": [1.0, 1.0], "close": [1.0, 1.0],
        "volume": [1.0, 1.0],
    }, index=pd.DatetimeIndex([
        pd.Timestamp("2026-01-01 09:30:00", tz="UTC"),
        pd.Timestamp("2026-01-01 09:35:00", tz="UTC"),
    ]))

    class FakeMarketData:
        def get_intraday_bars(self, *a, **kw):
            return pre_existing_bars

    # Both bars are safely complete by this "now".
    now = pd.Timestamp("2026-01-01 09:41:00", tz="UTC")
    feed = BarFeed(FakeMarketData(), "SPY", bar_size="5 mins", now_fn=lambda: now)

    run_live.warm_up_strategy(strat, feed, "SPY")

    # Cursor advanced past both pre-existing bars -- the live loop's next
    # poll will see them as already-emitted, not newly completed.
    assert feed.cursor == pd.Timestamp("2026-01-01 09:40:00", tz="UTC")
    # No indicator state to prime, so the strategy never saw these bars.
    assert strat.calls == 0


def test_warm_up_strategy_tolerates_no_bars_when_warmup_bars_zero(temp_db):
    class NoWarmupStrategy(BaseStrategy):
        name = "no_warmup_empty_test"

        def on_bar(self, bar, position=0.0):
            return None

    strat = NoWarmupStrategy()
    strat.symbols = ["SPY"]

    class EmptyMarketData:
        def get_intraday_bars(self, *a, **kw):
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    feed = BarFeed(EmptyMarketData(), "SPY", bar_size="5 mins")
    run_live.warm_up_strategy(strat, feed, "SPY")  # should not raise
    assert feed.cursor is None


# ---------------------------------------------------------------------------
# run_main: crash -> alert + hard exit (a lingering ibapi reader thread would
# otherwise keep a crashed process "active" so systemd never restarts it)
# ---------------------------------------------------------------------------

def test_run_main_crash_alerts_and_hard_exits(monkeypatch):
    exits = []
    alerts = []
    monkeypatch.setattr(run_live, "main", MagicMock(side_effect=ValueError("no data")))
    monkeypatch.setattr(run_live.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(run_live, "send_alert",
                        lambda kind, msg, **kw: alerts.append((kind, msg)))

    run_live.run_main()

    assert exits == [1]
    assert alerts == [("engine_crashed", "ValueError: no data")]


def test_run_main_passes_system_exit_through(monkeypatch):
    monkeypatch.setattr(run_live, "main", MagicMock(side_effect=SystemExit(78)))
    exit_mock = MagicMock()
    monkeypatch.setattr(run_live.os, "_exit", exit_mock)

    with pytest.raises(SystemExit) as exc:
        run_live.run_main()

    assert exc.value.code == 78
    exit_mock.assert_not_called()
