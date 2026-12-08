"""
What IBKR reports for VIX futures contracts (workflow 3.8: roll execution). Read-only: contract
details only, no market data, no orders. Needs Gateway; connects on RESEARCH_CLIENT_ID.

    python -m research.killed.vix_roll_carry.ibkr_contract_probe

For each symbol (VXM, and VIX, under which IBKR lists the full-size VX and any related trading
classes such as VXT, the VX trade-at-settlement product named in Cboe's product list as
"VX+VXT"; "VX" itself returns no security definition), lists every expiry IBKR returns with local symbol, trading class, last trade
date, multiplier, min tick, order types, valid exchanges and trading hours (first session only).
"""

from __future__ import annotations

import threading

from ibapi.contract import Contract

from research.session import Session

SYMBOLS = ("VXM", "VIX")


class _Details:
    def __init__(self, app):
        self.rows, self.done, self.errs = {}, {}, {}
        app.contractDetails = lambda r, cd: self.rows.setdefault(r, []).append(cd)
        app.contractDetailsEnd = lambda r: self.done[r].set()
        orig = app.error

        def error(req_id, *args, **kw):
            orig(req_id, *args, **kw)
            if req_id in self.done:
                self.errs[req_id] = args
                self.done[req_id].set()

        app.error = error
        self.app = app

    def market_rule(self, rule_id: int, timeout: float = 10.0):
        done, out = threading.Event(), []

        def cb(mid, increments):
            if mid == rule_id:
                out.extend((i.lowEdge, i.increment) for i in increments)
                done.set()

        self.app.marketRule = cb
        self.app.reqMarketRule(rule_id)
        done.wait(timeout)
        return out

    def lookup(self, req_id: int, contract: Contract, timeout: float = 15.0):
        self.done[req_id] = threading.Event()
        self.app.reqContractDetails(req_id, contract)
        self.done[req_id].wait(timeout)
        return self.rows.get(req_id, []), self.errs.get(req_id)


def main() -> None:
    with Session() as s:
        det = _Details(s._app)
        for i, sym in enumerate(SYMBOLS):
            c = Contract()
            c.symbol, c.secType, c.exchange, c.currency = sym, "FUT", "CFE", "USD"
            rows, err = det.lookup(9800 + i, c)
            print(f"\n=== {sym}: {len(rows)} contracts" + (f" | error {err}" if err and not rows else ""))
            classes = sorted({cd.contract.tradingClass for cd in rows})
            if len(classes) > 1:
                print("trading classes:", classes)
            for cd in sorted(rows, key=lambda d: (d.contract.tradingClass, d.contract.lastTradeDateOrContractMonth))[:12]:
                k = cd.contract
                print(f"{k.localSymbol:10} class={k.tradingClass:5} last={k.lastTradeDateOrContractMonth} "
                      f"mult={k.multiplier} tick={cd.minTick} conId={k.conId}")
            if rows:
                cd = rows[0]
                print("orderTypes:", cd.orderTypes)
                print("validExchanges:", cd.validExchanges, "| marketRuleIds:", cd.marketRuleIds,
                      "| timeZone:", cd.timeZoneId)
                print("tradingHours (first):", cd.tradingHours.split(";")[0])
                print("liquidHours (first):", cd.liquidHours.split(";")[0])
                print("longName:", cd.longName, "| category:", cd.category)
                for rule in {r for r in cd.marketRuleIds.split(",") if r}:
                    print(f"market rule {rule}:", det.market_rule(int(rule)))


if __name__ == "__main__":
    main()
