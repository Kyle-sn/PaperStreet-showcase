"""Session.poll_liveness: active probes that keep the RiskGate liveness guard fed."""

from unittest.mock import MagicMock

from research import session as session_module
from research.session import Session


def _session(account="DU1"):
    s = object.__new__(Session)
    s._account = account
    s._app = MagicMock()
    s._last_summary_request = 0.0
    return s


def test_poll_liveness_probes_every_call_and_summarizes_on_interval(monkeypatch):
    s = _session()
    now = [1000.0]
    monkeypatch.setattr(session_module.time, "time", lambda: now[0])

    s.poll_liveness()
    now[0] += 60
    s.poll_liveness()  # inside the summary interval
    now[0] += session_module.ACCOUNT_SUMMARY_POLL_SECONDS
    s.poll_liveness()

    assert s._app.request_current_time.call_count == 3
    assert s._app.request_account_summary.call_count == 2


def test_poll_liveness_skips_summary_without_account():
    s = _session(account=None)
    s.poll_liveness()
    s._app.request_current_time.assert_called_once()
    s._app.request_account_summary.assert_not_called()


def test_poll_liveness_noop_when_disconnected():
    s = _session()
    s._app = None
    s.poll_liveness()  # must not raise
    assert s.get_last_connection_ok() is None
