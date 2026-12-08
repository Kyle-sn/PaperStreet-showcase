"""
engine_config.py

Per-strategy-instance TOML configuration for the live engine. Each file under config/strategies/
describes one OS process's worth of engine state -- which strategy to run,
on which symbols/bar size/data basis, and which IBKR client IDs to connect
with. Loading and validation are split from run_live.py so the
collision/registration checks can run at startup (and in CI) without a real
TWS connection.

Config schema (TOML)
---------------------
instance            str   required, must equal the filename stem
enabled              bool  default True
strategy             str   required, must be a registered strategy name
symbols              list[str] | str   required
bar_size             str   default "1 day"
what_to_show         str   default "TRADES"
session_client_id     int   required
orders_client_id      int   required
paper_only           bool  default False
[params]                    strategy constructor kwargs
[parity] mode        str   optional (read by backtesting/parity.py)
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from strategy.registry import STRATEGY_REGISTRY
from utils.connection_constants import ORDERS_CLIENT_ID, RESEARCH_CLIENT_ID

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config" / "strategies"

# Client IDs assigned outside the per-instance config scheme (the Master
# Client ID, research scripts) -- excluded from the cross-config collision
# check since no strategy instance config is allowed to claim them.
RESERVED_CLIENT_IDS = frozenset({ORDERS_CLIENT_ID, RESEARCH_CLIENT_ID})

# Convention enforced together with the `harness` strategy-class attribute:
# any instance name under this prefix is a canary and must be paper-only.
HARNESS_PREFIX = "canary_"


class ConfigError(ValueError):
    """Raised by load_config/validate_configs for a malformed or colliding
    config. Callers (run_live.py) treat this as fatal: log, alert, exit(78)
    so a bad config can't crash-loop."""


@dataclass
class StrategyConfig:
    instance: str
    strategy: str
    symbols: list[str]
    session_client_id: int
    orders_client_id: int
    path: Path
    enabled: bool = True
    bar_size: str = "1 day"
    what_to_show: str = "TRADES"
    paper_only: bool = False
    params: dict = field(default_factory=dict)
    parity_mode: str | None = None

    @property
    def is_harness(self) -> bool:
        return self.instance.startswith(HARNESS_PREFIX)


def _require(data: dict, key: str, path: Path):
    if key not in data:
        raise ConfigError(f"{path}: missing required key {key!r}")
    return data[key]


def load_config(path: Path) -> StrategyConfig:
    """Parse one TOML file into a StrategyConfig.

    Raises ConfigError on any structural problem (missing key, instance/
    filename mismatch) -- a config that fails to parse should never be
    silently skipped.
    """
    with open(path, "rb") as f:
        data = tomllib.load(f)

    instance = _require(data, "instance", path)
    if instance != path.stem:
        raise ConfigError(
            f"{path}: instance {instance!r} does not match filename stem {path.stem!r}"
        )

    symbols = _require(data, "symbols", path)
    if isinstance(symbols, str):
        symbols = [symbols]  # tolerate a bare string in the TOML

    session_client_id = _require(data, "session_client_id", path)
    orders_client_id = _require(data, "orders_client_id", path)
    if session_client_id == orders_client_id:
        raise ConfigError(
            f"{path}: session_client_id and orders_client_id must differ "
            f"(both are {session_client_id})"
        )

    parity = data.get("parity", {})

    return StrategyConfig(
        instance=instance,
        strategy=_require(data, "strategy", path),
        symbols=list(symbols),
        session_client_id=session_client_id,
        orders_client_id=orders_client_id,
        path=path,
        enabled=bool(data.get("enabled", True)),
        bar_size=data.get("bar_size", "1 day"),
        what_to_show=data.get("what_to_show", "TRADES"),
        paper_only=bool(data.get("paper_only", False)),
        params=dict(data.get("params", {})),
        parity_mode=parity.get("mode"),
    )


def load_all_configs(config_dir: Path | None = None) -> list[StrategyConfig]:
    """Load every *.toml file in config_dir (default CONFIG_DIR), sorted by
    filename for deterministic error ordering. An empty/missing directory
    returns an empty list -- no configs is a valid (if inert) state."""
    directory = config_dir or CONFIG_DIR
    if not directory.is_dir():
        return []
    return [load_config(p) for p in sorted(directory.glob("*.toml"))]


def validate_configs(configs: list[StrategyConfig]) -> None:
    """Cross-config checks. Runs over
    *all* configs, enabled or not, so a currently-disabled config can't
    collide silently the moment it's turned on -- the one deliberate
    exception is symbol disjointness, which only matters between configs
    that are both actually running.

    Raises ConfigError on the first violation found.
    """
    if not configs:
        return

    names = [c.instance for c in configs]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ConfigError(f"Duplicate instance name(s) across config files: {dupes}")

    for c in configs:
        if c.strategy not in STRATEGY_REGISTRY:
            raise ConfigError(
                f"{c.path}: unknown strategy {c.strategy!r}. "
                f"Registered: {sorted(STRATEGY_REGISTRY)}"
            )

    enabled = [c for c in configs if c.enabled]
    symbol_owner: dict[str, str] = {}
    for c in enabled:
        for sym in c.symbols:
            if sym in symbol_owner and symbol_owner[sym] != c.instance:
                raise ConfigError(
                    f"Symbol {sym!r} claimed by both {symbol_owner[sym]!r} and {c.instance!r}"
                )
            symbol_owner[sym] = c.instance

    id_owner: dict[int, str] = {}
    for c in configs:
        for cid in (c.session_client_id, c.orders_client_id):
            if cid in RESERVED_CLIENT_IDS:
                raise ConfigError(
                    f"{c.path}: client id {cid} is reserved {sorted(RESERVED_CLIENT_IDS)} "
                    "and cannot be assigned to a strategy instance"
                )
            if cid in id_owner and id_owner[cid] != c.instance:
                raise ConfigError(
                    f"Client id {cid} claimed by both {id_owner[cid]!r} and {c.instance!r}"
                )
            id_owner[cid] = c.instance

    for c in configs:
        if c.is_harness:
            if not c.paper_only:
                raise ConfigError(f"{c.path}: canary instance must set paper_only = true")
            strategy_cls = STRATEGY_REGISTRY[c.strategy]
            if not getattr(strategy_cls, "harness", False):
                raise ConfigError(
                    f"{c.path}: canary instance's strategy class "
                    f"{strategy_cls.__name__} is not flagged harness = True"
                )
