"""Failure reporting and retry behaviour of IBKRMarketDataClient."""
from unittest.mock import MagicMock

import pytest

import market_data.ibkr_client as ibkr_client
from market_data.ibkr_client import HistoricalDataError, IBKRMarketDataClient

BAR = {"datetime": "20100104", "open": 1.0, "high": 1.0, "low": 1.0,
       "close": 1.0, "volume": 1.0}


def _client(monkeypatch, replies):
    """Each reqHistoricalData call plays the next reply: ("error", code, msg),
    ("timeout",), ("empty",) or ("bars",)."""
    monkeypatch.setattr(ibkr_client._mdb, "upsert_bars", lambda **kw: 1)
    monkeypatch.setattr(ibkr_client.time, "sleep", lambda s: None)
    ib = MagicMock()
    ib.historical_data_error = None
    replies = iter(replies)
    state = {}

    def _request(*args, **kwargs):
        reply = next(replies)
        ib.historical_data = [BAR] if reply[0] == "bars" else []
        if reply[0] == "error":
            ib.historical_data_error = (reply[1], reply[2])
        state["completed"] = reply[0] != "timeout"

    ib.reqHistoricalData.side_effect = _request
    ib._historical_data_event.wait.side_effect = lambda timeout: state["completed"]
    return IBKRMarketDataClient(ib), ib


def test_rejection_message_carries_ibkr_error(monkeypatch):
    client, ib = _client(monkeypatch, [("error", 200, "No security definition")])
    with pytest.raises(HistoricalDataError, match="error 200") as exc:
        client.get_historical_data("SPY", "2 D", "5 mins")
    assert exc.value.error_code == 200
    assert ib.reqHistoricalData.call_count == 1  # 200 is not retried


def test_transient_rejection_retries_once_then_succeeds(monkeypatch):
    client, ib = _client(monkeypatch, [("error", 162, "different IP address"), ("bars",)])
    df = client.get_historical_data("SPY", "2 D", "5 mins")
    assert len(df) == 1
    assert ib.reqHistoricalData.call_count == 2


def test_persistent_failure_raises_after_one_retry(monkeypatch):
    client, ib = _client(monkeypatch, [("timeout",), ("timeout",)])
    with pytest.raises(HistoricalDataError, match="Timed out"):
        client.get_historical_data("SPY", "2 D", "5 mins")
    assert ib.reqHistoricalData.call_count == 2


def test_empty_reply_is_distinguished_from_timeout(monkeypatch):
    client, _ = _client(monkeypatch, [("empty",), ("empty",)])
    with pytest.raises(HistoricalDataError, match="zero bars"):
        client.get_historical_data("SPY", "2 D", "5 mins")
