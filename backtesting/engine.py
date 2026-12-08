"""
engine.py

The backtest replay loop. It wires the pieces together but owns no policy of its
own: data comes pre-loaded, fills come from SimBroker, accounting from
Portfolio, and signals from the strategy.

The loop structure is what enforces the no-lookahead rule under the "next_open"
model: each bar first fills the order queued on the *previous* bar (at this
bar's open), and only then asks the strategy for a new signal off this bar's
close. The strategy can therefore never trade on information from the same bar
that produced the signal.
"""

from __future__ import annotations

from typing import Callable

import pandas as pd

from backtesting.broker import SimBroker
from backtesting.portfolio import Portfolio
from strategy.base_strategy import BaseStrategy

# (bar, position_in, orders, decision_state) -> None. See BacktestEngine's
# signal_hook parameter.
SignalHook = Callable[[dict, float, list, dict], None]


class BacktestEngine:
    """
    Replays bars through a strategy, broker, and portfolio.

    Parameters
    ----------
    data : pd.DataFrame
        Bars with a `datetime` column plus OHLCV, sorted oldest-first.
    strategy : BaseStrategy
        Configured strategy instance (symbol already set).
    portfolio : Portfolio
    broker : SimBroker
    fill : str
        "next_open" (fills the prior bar's signal at this bar's open) or "close"
        (fills this bar's signal at its own close). See config.FILL_MODELS.
    signal_hook : SignalHook | None
        Called once per *trading* bar (see `trade_start`) with
        `(bar, position_in, orders, decision_state)` — the position/orders/
        decision_state the strategy actually saw and produced for this bar,
        captured before the broker is given this bar's new orders (it may
        already reflect a fill from the *previous* bar's queued order under
        the "next_open" model, exactly mirroring what `on_bars` itself was
        called with). This is the nightly parity job's replay hook
        (backtesting/parity.py) — `None` (the default) costs nothing and
        changes no existing behavior.
    trade_start : object | None
        Bars with `bar["datetime"] < trade_start` still run through the
        strategy (so indicator state is warmed up) but their orders are
        discarded (never queued/filled) and `signal_hook` is not called for
        them — this mirrors `run_live.py::warm_up_strategy` exactly. `None`
        (the default) means every bar trades, unchanged from before this
        parameter existed.
    """

    def __init__(self, data: pd.DataFrame, strategy: BaseStrategy,
                 portfolio: Portfolio, broker: SimBroker, fill: str = "next_open",
                 signal_hook: SignalHook | None = None, trade_start=None):
        self.data = data
        self.strategy = strategy
        self.portfolio = portfolio
        self.broker = broker
        self.fill = fill
        self.signal_hook = signal_hook
        self.trade_start = trade_start

    def run(self) -> tuple[list[float], list]:
        """
        Execute the backtest.

        Returns
        -------
        (equity, timestamps)
            equity : list[float] — mark-to-market value at each bar close.
            timestamps : list — the `datetime` of each bar, aligned to equity.
        """
        equity: list[float] = []
        timestamps: list = []

        # Single-symbol engine: drive the strategy's one symbol. The strategy
        # interface is multi-symbol (on_bars), so wrap this bar as {symbol: bar};
        # for a single symbol the returned order list holds at most one order.
        # N-symbol driving (multiple data series, per-symbol Portfolio) is not
        # implemented — see docs/ROADMAP.md Backlog (multi-symbol backtester).
        symbol = self.strategy.symbol

        for bar in self.data.to_dict("records"):
            trading = self.trade_start is None or bar["datetime"] >= self.trade_start

            if self.fill == "next_open":
                # Fill the order(s) queued on the previous bar before generating
                # a new one — this is the lookahead barrier.
                for fill in self.broker.fill_pending(bar):
                    self._apply(fill)
                signals = self._signals(bar, symbol)
                if trading:
                    self._emit(bar, signals)
                    for signal in signals:
                        self.broker.queue(signal)
            else:  # close
                signals = self._signals(bar, symbol)
                if trading:
                    self._emit(bar, signals)
                    for signal in signals:
                        fill = self.broker.fill_now(signal, bar)
                        self._apply(fill)

            equity.append(self.portfolio.mark(bar["close"]))
            timestamps.append(bar["datetime"])

        return equity, timestamps

    def _signals(self, bar: dict, symbol: str) -> list:
        """Run the strategy on this bar and return its order list (never None)."""
        return self.strategy.on_bars(
            {symbol: bar}, {symbol: self.portfolio.position}
        ) or []

    def _emit(self, bar: dict, signals: list) -> None:
        if self.signal_hook is None:
            return
        self.signal_hook(bar, self.portfolio.position, signals, self.strategy.decision_state())

    def _apply(self, fill) -> None:
        if fill is None:
            return
        self.portfolio.apply(fill)
        self.strategy.on_fill(fill.action, fill.quantity, fill.price)
