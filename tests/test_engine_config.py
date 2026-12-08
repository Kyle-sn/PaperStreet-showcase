"""
Tests for utils/engine_config.py:
per-instance TOML config loading and cross-config validation.

All tests use a throwaway tmp_path directory instead of the real
config/strategies/ -- these are hermetic, no TWS/DB required.
"""

import pytest

from strategy.registry import STRATEGY_REGISTRY
from utils.engine_config import (
    ConfigError,
    StrategyConfig,
    load_all_configs,
    load_config,
    validate_configs,
)

# strategy/__init__.py (imported transitively via strategy.registry) registers
# these as real strategies, so they're valid `strategy = "..."` values below
# without any test-local registration.
REGISTERED_STRATEGY = "buy_and_hold"
OTHER_REGISTERED_STRATEGY = "timing_sma"


def _write(tmp_path, name, body):
    path = tmp_path / f"{name}.toml"
    path.write_text(body)
    return path


# ---------------------------------------------------------------------------
# load_config
# ---------------------------------------------------------------------------

def test_load_config_parses_all_fields(tmp_path):
    path = _write(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
bar_size = "1 day"
what_to_show = "TRADES"
paper_only = true

[params]
target_notional = 25000.0

[parity]
mode = "strict"
""")
    config = load_config(path)
    assert config.instance == "spy_bench"
    assert config.strategy == REGISTERED_STRATEGY
    assert config.symbols == ["SPY"]
    assert config.session_client_id == 5001
    assert config.orders_client_id == 101
    assert config.bar_size == "1 day"
    assert config.what_to_show == "TRADES"
    assert config.paper_only is True
    assert config.params == {"target_notional": 25000.0}
    assert config.parity_mode == "strict"
    assert config.enabled is True


def test_load_config_defaults_when_optional_fields_omitted(tmp_path):
    path = _write(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
""")
    config = load_config(path)
    assert config.enabled is True
    assert config.bar_size == "1 day"
    assert config.what_to_show == "TRADES"
    assert config.paper_only is False
    assert config.params == {}
    assert config.parity_mode is None


def test_load_config_tolerates_bare_string_symbol(tmp_path):
    path = _write(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = "SPY"
session_client_id = 5001
orders_client_id = 101
""")
    config = load_config(path)
    assert config.symbols == ["SPY"]


def test_load_config_instance_must_match_filename_stem(tmp_path):
    path = _write(tmp_path, "spy_bench", f"""
instance = "not_spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
""")
    with pytest.raises(ConfigError, match="does not match filename stem"):
        load_config(path)


@pytest.mark.parametrize("missing_key", ["instance", "strategy", "symbols",
                                         "session_client_id", "orders_client_id"])
def test_load_config_missing_required_key_raises(tmp_path, missing_key):
    fields = {
        "instance": 'instance = "spy_bench"',
        "strategy": f'strategy = "{REGISTERED_STRATEGY}"',
        "symbols": 'symbols = ["SPY"]',
        "session_client_id": "session_client_id = 5001",
        "orders_client_id": "orders_client_id = 101",
    }
    del fields[missing_key]
    path = _write(tmp_path, "spy_bench", "\n".join(fields.values()))
    with pytest.raises(ConfigError, match=f"missing required key {missing_key!r}"):
        load_config(path)


def test_load_config_rejects_matching_session_and_orders_client_id(tmp_path):
    path = _write(tmp_path, "spy_bench", f"""
instance = "spy_bench"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 5001
""")
    with pytest.raises(ConfigError, match="must differ"):
        load_config(path)


# ---------------------------------------------------------------------------
# load_all_configs
# ---------------------------------------------------------------------------

def test_load_all_configs_empty_dir_returns_empty_list(tmp_path):
    assert load_all_configs(tmp_path) == []


def test_load_all_configs_missing_dir_returns_empty_list(tmp_path):
    assert load_all_configs(tmp_path / "does_not_exist") == []


def test_load_all_configs_loads_every_toml_file(tmp_path):
    _write(tmp_path, "a", f"""
instance = "a"
strategy = "{REGISTERED_STRATEGY}"
symbols = ["SPY"]
session_client_id = 5001
orders_client_id = 101
""")
    _write(tmp_path, "b", f"""
instance = "b"
strategy = "{OTHER_REGISTERED_STRATEGY}"
symbols = ["QQQ"]
session_client_id = 5002
orders_client_id = 102
""")
    configs = load_all_configs(tmp_path)
    assert sorted(c.instance for c in configs) == ["a", "b"]


# ---------------------------------------------------------------------------
# validate_configs
# ---------------------------------------------------------------------------

def _config(instance, strategy=REGISTERED_STRATEGY, symbols=("SPY",),
           session_client_id=5001, orders_client_id=101, enabled=True,
           paper_only=False):
    return StrategyConfig(
        instance=instance,
        strategy=strategy,
        symbols=list(symbols),
        session_client_id=session_client_id,
        orders_client_id=orders_client_id,
        path=f"{instance}.toml",
        enabled=enabled,
        paper_only=paper_only,
    )


def test_validate_configs_empty_list_is_noop():
    validate_configs([])


def test_validate_configs_accepts_disjoint_valid_configs():
    validate_configs([
        _config("a", symbols=("SPY",), session_client_id=5001, orders_client_id=101),
        _config("b", symbols=("QQQ",), session_client_id=5002, orders_client_id=102),
    ])


def test_validate_configs_rejects_duplicate_instance_name():
    configs = [
        _config("a", session_client_id=5001, orders_client_id=101),
        _config("a", session_client_id=5002, orders_client_id=102),
    ]
    with pytest.raises(ConfigError, match="Duplicate instance name"):
        validate_configs(configs)


def test_validate_configs_rejects_unregistered_strategy():
    configs = [_config("a", strategy="not_a_real_strategy")]
    with pytest.raises(ConfigError, match="unknown strategy"):
        validate_configs(configs)


def test_validate_configs_rejects_symbol_overlap_among_enabled():
    configs = [
        _config("a", symbols=("SPY",), session_client_id=5001, orders_client_id=101),
        _config("b", symbols=("SPY",), session_client_id=5002, orders_client_id=102),
    ]
    with pytest.raises(ConfigError, match="claimed by both"):
        validate_configs(configs)


def test_validate_configs_allows_symbol_overlap_when_one_disabled():
    configs = [
        _config("a", symbols=("SPY",), session_client_id=5001, orders_client_id=101),
        _config("b", symbols=("SPY",), session_client_id=5002, orders_client_id=102,
               enabled=False),
    ]
    validate_configs(configs)  # should not raise


def test_validate_configs_rejects_reserved_client_id():
    configs = [_config("a", session_client_id=0, orders_client_id=101)]
    with pytest.raises(ConfigError, match="reserved"):
        validate_configs(configs)


def test_validate_configs_rejects_duplicate_client_id_across_instances():
    configs = [
        _config("a", session_client_id=5001, orders_client_id=101),
        _config("b", symbols=("QQQ",), session_client_id=5001, orders_client_id=102),
    ]
    with pytest.raises(ConfigError, match="claimed by both"):
        validate_configs(configs)


def test_validate_configs_canary_requires_paper_only():
    configs = [_config("canary_metronome", symbols=("SPY",), paper_only=False)]
    with pytest.raises(ConfigError, match="paper_only = true"):
        validate_configs(configs)


def test_validate_configs_canary_requires_harness_flagged_strategy(monkeypatch):
    # REGISTERED_STRATEGY (buy_and_hold) is not flagged harness=True, so a
    # canary_* instance naming it should be rejected even with paper_only set.
    configs = [_config("canary_metronome", symbols=("SPY",), paper_only=True)]
    with pytest.raises(ConfigError, match="not flagged harness"):
        validate_configs(configs)


def test_validate_configs_canary_passes_with_harness_flagged_strategy(monkeypatch):
    class _FakeHarnessStrategy:
        harness = True

    monkeypatch.setitem(STRATEGY_REGISTRY, "fake_canary_strategy", _FakeHarnessStrategy)
    configs = [_config("canary_metronome", strategy="fake_canary_strategy",
                       symbols=("SPY",), paper_only=True)]
    validate_configs(configs)  # should not raise
