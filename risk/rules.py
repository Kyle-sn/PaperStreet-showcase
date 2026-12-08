"""
rules.py

Individual pre-trade risk rules and the decision object they return.

Each rule is a self-contained object with a single `check(order, contract,
account_state, role="open") -> RiskDecision` method, so it can be unit-tested
in isolation against a fabricated `AccountState` (no TWS, no order handler).
`RiskGate` (see `gate.py`) composes them; it does not inline any of this logic.

Two rules are **latching / sticky** by design — once tripped they stay tripped
for the session and require a manual `reset()`:
- `KillSwitchRule`: a manual halt flag.
- `DailyLossLimitRule`: trips when session PnL breaches the loss limit and must
  NOT un-trip when a later (≤3-min-stale) heartbeat shows PnL recovering. The
  latch is what makes the circuit breaker a breaker and not a flapping gate.

`role` is the originating `OrderRequest.role`. A halt blocks new exposure, not
exits: the kill switch, the daily loss limit, a failed latch-store read and a
stale account heartbeat all let `role="reduce"` through. Rules trust that
role, because `RiskGate` runs `ReduceValidationRule` before any of them and
never forwards an unvalidated reduce (see `gate.py`).
"""

from __future__ import annotations

import time

from alerts import send_alert
from database import trading as _tdb
from risk.latch_store import current_trading_date
from utils.log_config import setup_logger

logger = setup_logger(__name__)


class RiskDecision:
    """Result of a risk check: an approval, or a rejection carrying the rule
    name and a human-readable reason."""

    __slots__ = ("approved", "rule", "reason")

    def __init__(self, approved: bool, rule: str | None = None, reason: str | None = None):
        self.approved = approved
        self.rule = rule
        self.reason = reason

    @classmethod
    def approve(cls) -> "RiskDecision":
        return cls(True)

    @classmethod
    def reject(cls, rule: str, reason: str) -> "RiskDecision":
        return cls(False, rule=rule, reason=reason)

    def __repr__(self) -> str:
        if self.approved:
            return "RiskDecision(approve)"
        return f"RiskDecision(reject, rule={self.rule!r}, reason={self.reason!r})"


class RiskRule:
    """Base class. A rule inspects the order/contract/account state and returns
    a `RiskDecision`. `name` is used in logs and rejection reasons."""

    name = "rule"

    def check(self, order, contract, account_state,
              role: str = "open") -> RiskDecision:  # pragma: no cover
        raise NotImplementedError


def position_from_account_state(contract, account_state) -> float:
    """Default position lookup for `ReduceValidationRule`: the broker position
    for `contract.symbol` in the snapshot, 0.0 when none is held. Keyed by
    symbol; swap the injected function to key by conId instead."""
    if account_state is None or not account_state.positions:
        return 0.0
    entry = account_state.positions.get(contract.symbol)
    return float(entry.get("position", 0.0)) if entry else 0.0


def working_reduce_quantity(contract, action: str) -> float:
    """Default working-reduce lookup for `ReduceValidationRule`, from the
    orders table (keyed by symbol, like the position lookup)."""
    return _tdb.get_working_reduce_quantity(contract.symbol, action)


class ReduceValidationRule(RiskRule):
    """Proves a `role="reduce"` order really only reduces before any rule lets
    it through a halt.

    Valid when the order is opposite in sign to the broker position and its
    quantity plus the unfilled quantity of reduces already working on the same
    position (same side) is at most |position|. Anything else -- no position,
    same direction as the position, a cover that would flip it, or two exits
    that together overshoot -- is rejected outright, halt or not: a reduce
    that would open exposure is a strategy bug, not an order to downgrade.

    The position is the last-known broker snapshot even when the account
    heartbeat is stale; that is the best information there is, and an exit
    against it is safer than no exit. Both lookups are injected so the
    position key can move from symbol to conId without touching this rule. A
    lookup that raises rejects (fail closed: an unvalidated reduce gets no
    bypass).
    """

    name = "reduce_validation"

    def __init__(self, position_fn=position_from_account_state,
                 working_reduce_qty_fn=working_reduce_quantity):
        self._position_fn = position_fn
        self._working_fn = working_reduce_qty_fn

    def check(self, order, contract, account_state, role: str = "open") -> RiskDecision:
        if role != "reduce":
            return RiskDecision.approve()

        qty = float(order.totalQuantity)
        try:
            position = float(self._position_fn(contract, account_state))
            working = float(self._working_fn(contract, order.action))
        except Exception as e:
            logger.error(f"Reduce validation lookup failed for {contract.symbol}: {e}")
            return RiskDecision.reject(self.name, f"cannot validate reduce ({e}) — failing closed")

        if position == 0:
            return RiskDecision.reject(self.name, "reduce with no position held")
        expected_action = "SELL" if position > 0 else "BUY"
        if order.action != expected_action:
            return RiskDecision.reject(
                self.name,
                f"{order.action} would increase position {position:g}, not reduce it",
            )
        if qty + working > abs(position):
            return RiskDecision.reject(
                self.name,
                f"reduce {qty:g} + working reduces {working:g} exceeds position {position:g}",
            )
        return RiskDecision.approve()


def _limit_or_reference_price(order, contract, account_state) -> float | None:
    """Best available price for a notional estimate: the order's own limit price
    when it has a usable one, else the last market price of the held position.
    None when neither exists (e.g. a market order opening a fresh position)."""
    lmt = getattr(order, "lmtPrice", None)
    # An unset lmtPrice is IBKR's unset-double sentinel (~1.8e308) or 0.0.
    if lmt is not None and 0.0 < lmt < 1e307:
        return lmt
    if account_state is not None:
        return account_state.reference_price(contract.symbol)
    return None


class OrderSizeRule(RiskRule):
    """Per-order size cap — a share cap and/or a notional cap.

    The share cap always applies. The notional cap applies only when a price is
    resolvable (limit price, or the position's last market price); for a market
    order opening a fresh position no mark exists, so the notional cap cannot be
    evaluated and is skipped with a warning rather than fail-closed (fail-closed
    would block every market-order entry). The share cap is the always-on guard;
    see `docs/RISK.md`.
    """

    name = "order_size"

    def __init__(self, max_shares: float | None = None, max_notional: float | None = None):
        self.max_shares = max_shares
        self.max_notional = max_notional

    def check(self, order, contract, account_state, role: str = "open") -> RiskDecision:
        qty = float(order.totalQuantity)

        if self.max_shares is not None and qty > self.max_shares:
            return RiskDecision.reject(
                self.name,
                f"order quantity {qty:g} exceeds per-order share cap {self.max_shares:g}",
            )

        if self.max_notional is not None:
            price = _limit_or_reference_price(order, contract, account_state)
            if price is None:
                logger.warning(
                    f"OrderSizeRule: no price available for {contract.symbol}; "
                    f"per-order notional cap not enforced for this order"
                )
            else:
                notional = qty * price
                if notional > self.max_notional:
                    return RiskDecision.reject(
                        self.name,
                        f"order notional ${notional:,.0f} (qty {qty:g} @ ${price:,.2f}) "
                        f"exceeds per-order notional cap ${self.max_notional:,.0f}",
                    )

        return RiskDecision.approve()


class KillSwitchRule(RiskRule):
    """Manual, sticky halt. When active, rejects every opening order until
    `reset()`; a validated `role="reduce"` still goes through, so a halt never
    traps an existing position.

    Same sticky-flag pattern as `DailyLossLimitRule`: flipping it on is a
    deliberate act (a person or a supervisory process); it never clears itself.

    Optionally backed by a `LatchStore` (`risk/latch_store.py`) so the trip is
    shared across every process pointed at the same account and survives a
    restart. `trip()`/`reset()`
    set the local `_tripped` flag first as a fail-safe -- rejecting starts
    immediately even if the persist call is slow or fails, logging + alerting
    (`latch_persist_failed`) rather than losing the trip on a failed write.
    `check()` then also consults the store: persisted state wins, so another
    process's trip is honored here too, and a store read that raises is
    treated as tripped (fail closed) -- an unreadable latch must never read
    as "clear". The one exception is a validated reduce, which fails open on
    an unreadable store: the worst case is an exit that the halt would have
    allowed anyway.
    """

    name = "kill_switch"

    def __init__(self, tripped: bool = False, latch_store=None, account: str = ""):
        self._tripped = tripped
        self._reason = "kill switch armed at startup" if tripped else None
        self._store = latch_store
        self._account = account

    @property
    def tripped(self) -> bool:
        return self._tripped

    def trip(self, reason: str = "manual") -> None:
        self._tripped = True
        self._reason = reason
        logger.warning(f"Kill switch TRIPPED: {reason}")
        self._persist(True, reason)

    def reset(self) -> None:
        self._tripped = False
        self._reason = None
        logger.warning("Kill switch RESET")
        self._persist(False, None)

    def _persist(self, tripped: bool, reason: str | None) -> None:
        if self._store is None:
            return
        try:
            self._store.write(self.name, tripped, reason, account=self._account)
        except Exception as e:
            logger.error(f"Kill switch latch persist failed: {e}")
            send_alert("latch_persist_failed", f"kill_switch persist failed: {e}")

    def check(self, order, contract, account_state, role: str = "open") -> RiskDecision:
        reduce = role == "reduce"
        if self._tripped:
            if reduce:
                logger.warning(f"Kill switch active; allowing validated reduce for {contract.symbol}")
                return RiskDecision.approve()
            return RiskDecision.reject(
                self.name, f"kill switch active — opening orders halted ({self._reason})"
            )
        if self._store is not None:
            try:
                if self._store.read(self.name, account=self._account):
                    if reduce:
                        logger.warning(
                            f"Kill switch active (another process); allowing validated "
                            f"reduce for {contract.symbol}"
                        )
                        return RiskDecision.approve()
                    return RiskDecision.reject(
                        self.name, "kill switch active — tripped by another process"
                    )
            except Exception as e:
                logger.error(f"Kill switch latch store read failed: {e}")
                if reduce:
                    return RiskDecision.approve()
                return RiskDecision.reject(
                    self.name, f"kill switch latch store unavailable ({e}) — failing closed"
                )
        return RiskDecision.approve()


class ConnectionLivenessRule(RiskRule):
    """Stale-data / connection-liveness guard.

    Rejects when the connection is down, the active `currentTime` probe has not
    been answered within `max_staleness_seconds`, or account data (the
    heartbeat) has not arrived or is older than that. This is a pre-trade
    check only — it does NOT reconnect or re-subscribe (reconnect
    logic is a separate, deferred build; see `docs/RISK.md` / `ROADMAP.md`).

    IBKR pushes account values only on change, so on a quiet account the
    heartbeat is kept fresh by the engine's periodic account-summary poll
    (`research/session.py::Session.poll_liveness`). The threshold must exceed
    that poll interval, or a live-but-quiet connection trips falsely.
    `now_fn` is injectable so the age comparison is deterministic in tests.

    The two staleness checks differ for a validated `role="reduce"`. A stale
    or missing probe means the order path itself is in doubt, so it rejects
    everything. A stale or missing heartbeat with a live probe means only the
    account view is old: opens are blocked, but a reduce goes through against
    the last-known position (which `ReduceValidationRule` already checked),
    with a warning.
    """

    name = "connection_liveness"

    def __init__(self, max_staleness_seconds: float, now_fn=time.time):
        self.max_staleness_seconds = max_staleness_seconds
        self._now = now_fn

    def check(self, order, contract, account_state, role: str = "open") -> RiskDecision:
        if account_state is None or not account_state.is_connected:
            return RiskDecision.reject(self.name, "connection not confirmed live")

        probe = account_state.last_connection_ok
        if probe is None:
            return RiskDecision.reject(self.name, "no connection probe reply received yet")
        probe_age = self._now() - probe
        if probe_age > self.max_staleness_seconds:
            return RiskDecision.reject(
                self.name,
                f"connection probe stale: last reply {probe_age:.0f}s ago "
                f"exceeds {self.max_staleness_seconds:.0f}s threshold",
            )

        heartbeat = account_state.last_heartbeat
        if heartbeat is None:
            stale_reason = "no account heartbeat received yet"
        else:
            age = self._now() - heartbeat
            if age <= self.max_staleness_seconds:
                return RiskDecision.approve()
            stale_reason = (f"account data stale: last heartbeat {age:.0f}s ago "
                            f"exceeds {self.max_staleness_seconds:.0f}s threshold")

        if role == "reduce":
            logger.warning(
                f"{stale_reason}; allowing validated reduce for {contract.symbol} "
                f"against the last-known position"
            )
            return RiskDecision.approve()
        return RiskDecision.reject(self.name, stale_reason)


class DailyLossLimitRule(RiskRule):
    """Latching session loss limit (circuit breaker).

    Trips when session PnL (realized + unrealized) drops to or below
    `loss_limit` (a negative number). Once tripped it stays tripped for the
    session regardless of any subsequent PnL recovery, and requires a manual
    `reset()` — this latch is the whole point: a breaker that un-trips on the
    next heartbeat showing a bounce is not a breaker.

    PnL is read from the account snapshot, so enforcement is only as fresh as
    the ≤3-min account-update cadence — a deliberate, documented granularity
    (see `docs/RISK.md`). When PnL is unavailable (no data yet) the rule cannot
    judge and approves; the liveness rule is what guards missing data.

    Optionally backed by a `LatchStore` (`risk/latch_store.py`), scoped per ET
    trading date (`current_trading_date()`) so the day's trip is shared across
    processes and auto-expires the moment the ET calendar date rolls over —
    a new date is simply a different, untripped store key, not something this
    rule has to notice and clear itself. Same persist-then-alert and
    fail-closed-read pattern as `KillSwitchRule`; see its docstring.

    A validated `role="reduce"` is always allowed, but it still goes through
    the full evaluation: a breach first seen on an exit trips and persists the
    latch like any other, so the opens that follow are blocked. A failed store
    read on a reduce falls through to the PnL check instead of rejecting. This
    rule blocks opens; it never forces an exit, and it is not the tail bound
    (position sizing is; see `docs/RISK.md`).
    """

    name = "daily_loss_limit"

    def __init__(self, loss_limit: float, latch_store=None, account: str = "",
                 trading_date_fn=current_trading_date):
        self.loss_limit = loss_limit
        self._tripped = False
        self._tripped_date = None
        self._store = latch_store
        self._account = account
        self._trading_date_fn = trading_date_fn

    @property
    def tripped(self) -> bool:
        return self._tripped and self._tripped_date == self._trading_date_fn()

    def reset(self) -> None:
        self._tripped = False
        self._tripped_date = None
        logger.warning("Daily loss limit RESET")
        self._persist(self._trading_date_fn(), False, None)

    def _persist(self, trading_date: str, tripped: bool, reason: str | None) -> None:
        if self._store is None:
            return
        try:
            self._store.write(self.name, tripped, reason, account=self._account,
                              trading_date=trading_date)
        except Exception as e:
            logger.error(f"Daily loss limit latch persist failed: {e}")
            send_alert("latch_persist_failed", f"daily_loss_limit persist failed: {e}")

    def check(self, order, contract, account_state, role: str = "open") -> RiskDecision:
        reduce = role == "reduce"
        trading_date = self._trading_date_fn()
        reject_reason = None

        # Sticky within the trading date: stay tripped once breached today.
        # A different date is a different store key (below) as well as a
        # local-flag mismatch here, so no explicit expiry step is needed.
        if self._tripped and self._tripped_date == trading_date:
            reject_reason = (f"daily loss limit tripped (limit ${self.loss_limit:,.0f}) — "
                             f"opening orders halted for the session, manual reset required")

        if reject_reason is None and self._store is not None:
            try:
                if self._store.read(self.name, account=self._account, trading_date=trading_date):
                    self._tripped = True
                    self._tripped_date = trading_date
                    reject_reason = (f"daily loss limit tripped (limit ${self.loss_limit:,.0f}) — "
                                     f"tripped by another process, manual reset required")
            except Exception as e:
                logger.error(f"Daily loss limit latch store read failed: {e}")
                if not reduce:
                    return RiskDecision.reject(
                        self.name,
                        f"daily loss limit latch store unavailable ({e}) — failing closed",
                    )

        if reject_reason is None:
            pnl = account_state.session_pnl if account_state is not None else None
            if pnl is not None and pnl <= self.loss_limit:
                self._tripped = True
                self._tripped_date = trading_date
                logger.warning(
                    f"Daily loss limit TRIPPED: session PnL ${pnl:,.0f} "
                    f"breached limit ${self.loss_limit:,.0f}"
                )
                reason = (f"session PnL ${pnl:,.0f} breached daily loss limit "
                         f"${self.loss_limit:,.0f}")
                self._persist(trading_date, True, reason)
                reject_reason = f"{reason} — latching, manual reset required"

        if reject_reason is None:
            return RiskDecision.approve()
        if reduce:
            logger.warning(
                f"Daily loss limit tripped; allowing validated reduce for {contract.symbol}"
            )
            return RiskDecision.approve()
        return RiskDecision.reject(self.name, reject_reason)
