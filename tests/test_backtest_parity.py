"""
Tests for backtesting/parity.py.

`run_instance_parity` is DB reads plus an in-process backtest replay -- no
TWS connection, same hermetic pattern as tests/test_eod_checks.py. A small
deterministic test strategy (registered into STRATEGY_REGISTRY the same way
tests/test_engine_config.py fakes a harness strategy) stands in for the real
canaries so the bar-count/date arithmetic stays simple: it buys 1 share the
first bar it is flat, then holds forever.
"""

import datetime
import json
from pathlib import Path

import pandas as pd
import pytest

from backtesting import parity
from database import db as db_module
from database import market_data as _mdb
from database import trading as _tdb
from market_data.bar_feed import BAR_SECONDS
from strategy.base_strategy import BaseStrategy
from strategy.registry import STRATEGY_REGISTRY
from utils import market_calendar
from utils.engine_config import StrategyConfig

SYMBOL = "ZZZ"
BAR_SIZE = "5 mins"
STRATEGY_NAME = "parity_test_strategy"
# Fixed rather than datetime.date.today(): strategy_signals.signal_at defaults
# to SQLite's own UTC "now", while a wall-clock "today" would be the test
# runner's *local* date -- these two can legitimately disagree for several
# hours around UTC midnight in any timezone behind UTC, which is exactly the
# day-boundary flakiness tests/test_eod_checks.py's today()-based tests are
# already exposed to. Pinning both the bars and the ledger rows below to this
# date (via an explicit signal_at patch, see _seed_clean_ledger) sidesteps it
# entirely rather than reproducing it.
TRADING_DATE = datetime.date(2026, 9, 30)


class _BuyOnceHoldStrategy(BaseStrategy):
    """Buys 1 share the first bar it is flat, then holds forever --
    deterministic and price-independent, so the expected live ledger for a
    full day can be computed in closed form (see module docstring)."""
    name = STRATEGY_NAME
    harness = True

    def __init__(self):
        self._n = 0
        self._last = {}

    def on_bar(self, bar, position=0.0):
        self._n += 1
        order = self.buy(1) if position == 0 else None
        self._last = {"position": position, "n": self._n}
        return order

    def decision_state(self):
        return dict(self._last)


@pytest.fixture(autouse=True)
def _register_test_strategy(monkeypatch):
    monkeypatch.setitem(STRATEGY_REGISTRY, STRATEGY_NAME, _BuyOnceHoldStrategy)


@pytest.fixture
def config():
    return StrategyConfig(
        instance="parity_test", strategy=STRATEGY_NAME, symbols=[SYMBOL],
        session_client_id=9001, orders_client_id=9002, path=Path("parity_test.toml"),
        bar_size=BAR_SIZE, what_to_show="TRADES", paper_only=True,
        parity_mode="strict",
    )


def _session_bar_count(d: datetime.date) -> int:
    return market_calendar.expected_bar_count(d, BAR_SECONDS[BAR_SIZE])


def _upsert_session_bars(d: datetime.date, n: int):
    open_et = pd.Timestamp(datetime.datetime.combine(d, market_calendar.SESSION_OPEN),
                           tz="America/New_York")
    open_utc = open_et.tz_convert("UTC")
    bars = [
        {"datetime": open_utc + pd.Timedelta(minutes=5 * i),
         "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.2, "volume": 1000}
        for i in range(n)
    ]
    _mdb.upsert_bars(SYMBOL, bars, bar_size=BAR_SIZE, what_to_show="TRADES")


def _expected_sequence(n: int) -> list[dict]:
    """The (position, action, quantity, decision_state) every bar of a clean
    day should produce for `_BuyOnceHoldStrategy`, in order."""
    rows = []
    position = 0.0
    for i in range(n):
        n_calls = i + 1
        action = "BUY" if position == 0 else None
        quantity = 1 if action else None
        rows.append({
            "position": position, "n": n_calls, "action": action, "quantity": quantity,
        })
        if action == "BUY":
            position = 1.0  # fills at the *next* bar's open under next_open
    return rows


def _seed_clean_ledger(instance: str, rows: list[dict], trading_date: datetime.date = TRADING_DATE):
    for row in rows:
        signal_id = _tdb.save_signal(
            strategy_name=STRATEGY_NAME, symbol=SYMBOL, action=row["action"],
            quantity=row["quantity"], instance=instance,
            decision_state=json.dumps({"position": row["position"], "n": row["n"]}),
        )
        with db_module.get_connection() as conn:
            conn.execute(
                "UPDATE strategy_signals SET signal_at = ? WHERE id = ?",
                (f"{trading_date.isoformat()}T15:00:00.000Z", signal_id),
            )


# ---------------------------------------------------------------------------
# decision_states_match / _values_match
# ---------------------------------------------------------------------------

def test_decision_states_match_exact():
    assert parity.decision_states_match({"a": 1, "b": "x"}, {"a": 1, "b": "x"})


def test_decision_states_match_float_tolerance():
    assert parity.decision_states_match({"z": 1.0000000001}, {"z": 1.0000000002})


def test_decision_states_match_fails_on_value_diff():
    assert not parity.decision_states_match({"a": 1}, {"a": 2})


def test_decision_states_match_fails_on_key_diff():
    assert not parity.decision_states_match({"a": 1}, {"a": 1, "b": 2})


def test_decision_states_match_nested_dict():
    assert parity.decision_states_match({"a": {"x": 1}}, {"a": {"x": 1}})
    assert not parity.decision_states_match({"a": {"x": 1}}, {"a": {"x": 2}})


# ---------------------------------------------------------------------------
# run_instance_parity
# ---------------------------------------------------------------------------

def test_skips_when_bar_count_incomplete(temp_db, config):
    d = TRADING_DATE
    _upsert_session_bars(d, _session_bar_count(d) - 1)

    result = parity.run_instance_parity(config, d)

    assert result.skipped
    assert "short of expected" in result.skip_reason
    assert result.ok
    assert result.diffs == []


def test_skips_for_non_intraday_bar_size(temp_db, config):
    config.bar_size = "1 day"
    result = parity.run_instance_parity(config, TRADING_DATE)
    assert result.skipped
    assert result.ok


def test_clean_when_ledger_matches_sim_exactly(temp_db, config):
    d = TRADING_DATE
    n = _session_bar_count(d)
    _upsert_session_bars(d, n)
    _seed_clean_ledger(config.instance, _expected_sequence(n))

    result = parity.run_instance_parity(config, d)

    assert not result.skipped
    assert result.ok
    assert result.diffs == []
    assert result.diverged_bars == []
    assert result.expected_bars == result.actual_bars == n


def test_detects_decision_state_diff(temp_db, config):
    d = TRADING_DATE
    n = _session_bar_count(d)
    _upsert_session_bars(d, n)
    rows = _expected_sequence(n)
    # Corrupt bar 1's recorded decision_state (position still agrees: both 1.0).
    rows[1] = dict(rows[1], n=999)
    _seed_clean_ledger(config.instance, rows)

    result = parity.run_instance_parity(config, d)

    assert not result.ok
    kinds = {diff.kind for diff in result.diffs}
    assert "decision_state" in kinds
    assert any(diff.index == 1 for diff in result.diffs)


def test_detects_order_diff(temp_db, config):
    d = TRADING_DATE
    n = _session_bar_count(d)
    _upsert_session_bars(d, n)
    rows = _expected_sequence(n)
    # Bar 0 (flat, agrees at position 0.0): live recorded no order, sim buys.
    rows[0] = dict(rows[0], action=None, quantity=None)
    _seed_clean_ledger(config.instance, rows)

    result = parity.run_instance_parity(config, d)

    assert not result.ok
    order_diffs = [diff for diff in result.diffs if diff.kind == "order"]
    assert len(order_diffs) == 1 and order_diffs[0].index == 0


def test_position_divergence_is_informational_not_a_failure(temp_db, config):
    d = TRADING_DATE
    n = _session_bar_count(d)
    _upsert_session_bars(d, n)
    rows = _expected_sequence(n)
    # Bar 2's live position disagrees with sim (2.0 vs sim's 1.0) -- also
    # corrupt its action/decision_state so we can prove they're NOT diffed.
    rows[2] = dict(rows[2], position=2.0, n=999, action="SELL", quantity=7)
    _seed_clean_ledger(config.instance, rows)

    result = parity.run_instance_parity(config, d)

    assert result.ok
    assert result.diffs == []
    assert result.diverged_bars == [2]


def test_bar_count_mismatch_between_ledger_and_sim(temp_db, config):
    d = TRADING_DATE
    n = _session_bar_count(d)
    _upsert_session_bars(d, n)
    rows = _expected_sequence(n)
    _seed_clean_ledger(config.instance, rows[:-1])  # one fewer ledger row than bars

    result = parity.run_instance_parity(config, d)

    assert not result.ok
    bar_count_diffs = [diff for diff in result.diffs if diff.kind == "bar_count"]
    assert len(bar_count_diffs) == 1 and bar_count_diffs[0].index == -1


# ---------------------------------------------------------------------------
# run_parity_job / format_alert_message
# ---------------------------------------------------------------------------

def test_run_parity_job_filters_to_enabled_harness_instances(monkeypatch):
    harness_enabled = StrategyConfig(
        instance="a", strategy="x", symbols=["A"], session_client_id=1,
        orders_client_id=2, path=Path("a.toml"), enabled=True,
    )
    harness_disabled = StrategyConfig(
        instance="canary_b", strategy="x", symbols=["B"], session_client_id=3,
        orders_client_id=4, path=Path("b.toml"), enabled=False,
    )
    non_harness = StrategyConfig(
        instance="spy_bench", strategy="x", symbols=["C"], session_client_id=5,
        orders_client_id=6, path=Path("c.toml"), enabled=True,
    )
    harness_enabled.instance = "canary_a"  # is_harness checks the instance name prefix

    monkeypatch.setattr(parity, "load_all_configs",
                        lambda config_dir=None: [harness_enabled, harness_disabled, non_harness])
    seen = []
    monkeypatch.setattr(parity, "run_instance_parity",
                        lambda c, d: seen.append(c.instance) or parity.ParityResult(c.instance, "X", d))

    parity.run_parity_job(datetime.date(2026, 9, 30))
    assert seen == ["canary_a"]


def test_format_alert_message_all_clean():
    r = parity.ParityResult("canary_a", "A", datetime.date(2026, 9, 30))
    msg = parity.format_alert_message([r], datetime.date(2026, 9, 30))
    assert "all instance(s) clean" in msg


def test_format_alert_message_reports_skips_when_otherwise_clean():
    r = parity.ParityResult("canary_a", "A", datetime.date(2026, 9, 30),
                            skipped=True, skip_reason="bar count short")
    msg = parity.format_alert_message([r], datetime.date(2026, 9, 30))
    assert "skipped" in msg and "bar count short" in msg


def test_format_alert_message_consolidates_failures():
    r = parity.ParityResult("canary_a", "A", datetime.date(2026, 9, 30))
    r.diffs.append(parity.BarDiff(0, "order", "live=None sim=('BUY', 1)"))
    msg = parity.format_alert_message([r], datetime.date(2026, 9, 30))
    assert "canary_a" in msg and "1 diff(s)" in msg


# ---------------------------------------------------------------------------
# main() -- strict-mode alerting
# ---------------------------------------------------------------------------

def test_main_alerts_on_strict_failure(monkeypatch):
    failing = parity.ParityResult("canary_a", "A", datetime.date(2026, 9, 30), parity_mode="strict")
    failing.diffs.append(parity.BarDiff(0, "order", "mismatch"))
    monkeypatch.setattr(parity, "run_parity_job", lambda d: [failing])
    monkeypatch.setattr("sys.argv", ["parity.py", "--date", "2026-09-30"])

    import alerts
    calls = []
    monkeypatch.setattr(alerts, "send_alert", lambda kind, msg, **kw: calls.append((kind, msg)))

    parity.main()
    assert len(calls) == 1 and calls[0][0] == "parity_diff"


def test_main_does_not_alert_when_clean(monkeypatch):
    clean = parity.ParityResult("canary_a", "A", datetime.date(2026, 9, 30), parity_mode="strict")
    monkeypatch.setattr(parity, "run_parity_job", lambda d: [clean])
    monkeypatch.setattr("sys.argv", ["parity.py", "--date", "2026-09-30"])

    import alerts
    calls = []
    monkeypatch.setattr(alerts, "send_alert", lambda kind, msg, **kw: calls.append((kind, msg)))

    parity.main()
    assert calls == []


def test_main_does_not_alert_when_not_strict(monkeypatch):
    failing = parity.ParityResult("canary_a", "A", datetime.date(2026, 9, 30), parity_mode=None)
    failing.diffs.append(parity.BarDiff(0, "order", "mismatch"))
    monkeypatch.setattr(parity, "run_parity_job", lambda d: [failing])
    monkeypatch.setattr("sys.argv", ["parity.py", "--date", "2026-09-30"])

    import alerts
    calls = []
    monkeypatch.setattr(alerts, "send_alert", lambda kind, msg, **kw: calls.append((kind, msg)))

    parity.main()
    assert calls == []
