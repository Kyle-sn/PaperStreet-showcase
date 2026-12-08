"""
gate.py

`RiskGate` — the single pre-trade checkpoint. `orders/order_handler.py::
place_order` calls `gate.check(order, contract, account_state)` before
`app.placeOrder`; the order is submitted only on approval.

The gate composes the isolated rules in `rules.py` and runs them in order,
returning the FIRST rejection (and logging it). No rule logic is inlined here or
in `place_order` — the gate only sequences rules and surfaces their decision, so
each rule stays independently testable. See `docs/RISK.md`.

Rule order (first reject wins): kill switch → connection liveness → daily loss
limit → order size. Liveness precedes the loss limit so the loss limit only
evaluates fresh PnL.

A `role="reduce"` order is first checked by the gate's `ReduceValidationRule`,
which runs before every rule because the rules let a reduce through a halt
without re-checking it. A gate built without a validator has no way to prove a
reduce claim, so it treats every reduce as an open.
"""

from __future__ import annotations

from dataclasses import dataclass

from alerts import send_alert
from risk.latch_store import LatchStore
from risk.rules import (
    ConnectionLivenessRule,
    DailyLossLimitRule,
    KillSwitchRule,
    OrderSizeRule,
    ReduceValidationRule,
    RiskDecision,
    position_from_account_state,
    working_reduce_quantity,
)
from utils.log_config import setup_logger

logger = setup_logger(__name__)


@dataclass
class RiskConfig:
    """Tunable risk limits.

    Defaults are sized for the paper-trading deployable capital track (see
    `docs/RISK.md` → Capital Tracks). They are deliberately conservative
    pre-live placeholder values and MUST be reviewed before a live account:

    - `daily_loss_limit` is a drawdown-budget breaker — the binding constraint
      that keeps equity comfortably above the track's floor.
    - `max_order_shares` / `max_order_notional` are fat-finger ceilings sized
      well above a single entry's typical notional, not tight operating limits.
    - `max_staleness_seconds` sits above IBKR's update cadence so a
      quiet-but-live connection is not falsely tripped.

    Real values are set in the private working repo; the numbers below are
    illustrative placeholders, not the actual deployed limits.

    `latch_store`/`account`: when
    `latch_store` is set, the kill switch and daily loss limit persist their
    trips there, scoped to `account`, so a trip survives a restart and is
    shared across every process pointed at the same account. `latch_store`
    defaults to `None` (pure in-memory) so existing callers and tests are
    unaffected.
    """

    max_order_shares: float | None = 1_000.0
    max_order_notional: float | None = 100_000.0
    max_staleness_seconds: float = 420.0
    daily_loss_limit: float = -10_000.0
    kill_switch_active: bool = False
    latch_store: LatchStore | None = None
    account: str = ""


class RiskGate:
    """Runs a list of `RiskRule`s; first rejection wins and is logged.

    `reduce_validator` (a `ReduceValidationRule`) vets every `role="reduce"`
    order before the rules see it; without one, reduces are treated as opens.
    """

    def __init__(self, rules, reduce_validator: ReduceValidationRule | None = None):
        self._rules = list(rules)
        self._reduce_validator = reduce_validator

    def check(self, order, contract, account_state, role: str = "open") -> RiskDecision:
        if role == "reduce":
            if self._reduce_validator is None:
                logger.warning("RiskGate has no reduce validator; treating reduce as open")
                role = "open"
            else:
                decision = self._reduce_validator.check(order, contract, account_state, role=role)
                if not decision.approved:
                    self._log_reject(order, contract, role, decision)
                    return decision
        for rule in self._rules:
            decision = rule.check(order, contract, account_state, role=role)
            if not decision.approved:
                self._log_reject(order, contract, role, decision)
                return decision
        return RiskDecision.approve()

    @staticmethod
    def _log_reject(order, contract, role, decision) -> None:
        logger.warning(
            f"RiskGate REJECT|symbol={getattr(contract, 'symbol', '?')}"
            f"|action={getattr(order, 'action', '?')}"
            f"|qty={getattr(order, 'totalQuantity', '?')}|role={role}"
            f"|rule={decision.rule}|reason={decision.reason}"
        )

    def rule(self, name: str):
        """Return the composed rule with `name`, or None. Lets callers reach the
        stateful rules (e.g. to trip/reset the kill switch or loss limit)."""
        for rule in self._rules:
            if getattr(rule, "name", None) == name:
                return rule
        return None

    @property
    def kill_switch(self) -> KillSwitchRule | None:
        return self.rule(KillSwitchRule.name)

    @property
    def loss_limit(self) -> DailyLossLimitRule | None:
        return self.rule(DailyLossLimitRule.name)

    def trip_kill_switch(self, reason: str = "manual") -> None:
        ks = self.kill_switch
        if ks is not None:
            ks.trip(reason)
            # Single choke point for every kill-switch trigger (today:
            # reconciliation divergence -- run_live.py::run_daily_reconciliation),
            # so a new trigger added later gets the alert for free.
            send_alert("kill_switch", reason)


def build_risk_gate(config: RiskConfig | None = None,
                    position_fn=position_from_account_state,
                    working_reduce_qty_fn=working_reduce_quantity) -> RiskGate:
    """Assemble the default gate from a `RiskConfig`. The two lookups feed the
    reduce validator; override them to change the position key (e.g. conId)
    or to test without a database."""
    config = config or RiskConfig()
    rules = [
        KillSwitchRule(tripped=config.kill_switch_active, latch_store=config.latch_store,
                       account=config.account),
        ConnectionLivenessRule(config.max_staleness_seconds),
        DailyLossLimitRule(config.daily_loss_limit, latch_store=config.latch_store,
                           account=config.account),
        OrderSizeRule(config.max_order_shares, config.max_order_notional),
    ]
    validator = ReduceValidationRule(position_fn=position_fn,
                                     working_reduce_qty_fn=working_reduce_qty_fn)
    return RiskGate(rules, reduce_validator=validator)
