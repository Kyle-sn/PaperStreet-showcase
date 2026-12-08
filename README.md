# PaperStreet

A systematic trading system for US equities and futures, built on the Interactive Brokers API. It targets medium-frequency strategies (hold times from minutes to weeks). It has an event-driven backtesting engine, a staged research pipeline built to kill bad hypotheses cheaply, and an unattended production deployment.

I run market operations at a derivatives exchange by day. This is the participant side of that same world, built for the love of the operational architecture. V1 was Java (2022); V2 is a ground-up Python rewrite (2026).

## Status: paper trading only

**No strategy trades real money, and none is planned right now.** Every research candidate so far has been rejected on its own evidence (see below). The production host runs two **canary** strategies on an IBKR **paper** account: `canary_metronome` (SPY, a fixed-schedule order generator) and `canary_zrevert` (QQQ, a z-score mean-reversion signal). Their job is to push real order flow through the engine and infrastructure in market hours: connection recovery, broker-as-source-of-truth resync, reconciliation, alerting, the daily start/stop, and a nightly check that a live day replays identically in the backtester. They are infrastructure exercises, not alpha, and are exempt from the research process. Going live would be a separate decision, made only once a strategy clears its out-of-sample gate.

This is a curated public mirror of a private working repo. Broker account identifiers, pre-live risk-limit values, host addresses, and cloud resource names are redacted or replaced with placeholders. Anything not yet killed or shipped stays private. What's here is the architecture, the deployment, the backtesting and research methodology, and a set of documented strategy rejections.

---

## Start here: `research/killed/`

Most of the research this system has produced ended in a documented rejection, not a deployed strategy. That's by design. Each subdirectory under `research/killed/` is a candidate that went through the staged research workflow (see `research/killed/research_notes/`) and stopped there, with the code, diagnostics, and reasoning preserved:

- **`spy_short_reversal`**: Connors RSI(2) mean-reversion overlay on SPY. Passed in-sample and a plateau check, but parked at the out-of-sample gate. It didn't beat a plain 200-day timing benchmark or buy-and-hold, net of realized cash rates.
- **`overnight_drift`**: close-to-open SPY drift. Gross Sharpe beat buy-and-hold; net of round-trip costs, it didn't. The failure is a structural cost asymmetry, not decay.
- **`intraday_conditional`**: conditional intraday continuation/reversion on QQQ. Rejected at the in-sample EDA stage. The cross-tabs were non-monotonic, no bucket cleared a basic significance bar, and the effect's sign inverted across window lengths.
- **`diversified_trend`**: time-series momentum across a diversified CME futures basket. Killed on a drought-regime robustness check. Nearly the whole lifetime Sharpe came from one five-year window, and the remaining subperiod was flat with a deep drawdown.
- **`basket_statarb`**: cointegrated-basket mean reversion (Johansen/Box-Tiao weights, OU half-life screens). The discovery and validation tooling is built and tested. No candidate basket has cleared the half-life and weight-stability gates.
- **`petroleum_status_drift`**: event drift in crude futures after surprises in the weekly EIA inventory report. Parked before the hypothesis was ever tested, because the data-depth gate failed. Most of IBKR's nominal CL history on this account turned out to be placeholder bars (`open==high==low==close`, zero volume). That left 101 usable events against a pre-committed floor of 200. The EIA event data and the depth-probe tooling are reusable.

- **`stress_residual_reversal`**: beta-neutral residual reversal on 1,000 liquid US stocks, scaled by a VIX-percentile exposure ramp and hedged with SPY. Killed in-sample: with the full idea (ramp, vol-scaled sizing, hedge, pre-declared costs) net Sharpe was 0.05, 2x-cost Sharpe -0.35 and deflated Sharpe 0.25 on 14 trials. The unsized book (Sharpe 0.37) was carried by 2008 and 2020 and did not survive sizing and the hedge. The holdout was never opened. The IBKR daily pull, point-in-time universe build and study engine are reusable.
- **`vix_roll_carry`**: short VXM when the held VIX future's daily roll-down is large (an insurance premium). The one candidate to reach the holdout: development Sharpe 1.11 (deflated 0.99 on 8 trials, max drawdown -4.6%), but the frozen configuration scored 0.15 on 2021 to 2026 against a pre-committed bar of 0.55, while the unconditional short earned 0.69. Sharpe fell in every period. The Cboe VX store and the VXM contract probe are reusable.
- **`treasury_auction_cycle`**: short ZN into Treasury coupon auctions and long after (dealer-inventory concession). Dropped at stage 3: net Sharpe between -0.40 and +0.07 across 9 pre-committed configurations, best cell 0.02 at 2x cost. The end-of-month cluster lost everywhere because ZN tends to rally in the last third of the month. 33 trials counted and the holdout was never opened. The auction calendar loader, the settlement-based front series and a study engine with placebo controls are reusable.

Every candidate follows `docs/RESEARCH_PROCESS.md`: a split into development data and a holdout is fixed before any returns are computed, iteration on development data is free but every run is logged in a trial ledger, a frozen configuration must clear a written promotion bar (net Sharpe, deflated Sharpe, year-by-year consistency, parameter plateau, 2x costs, benchmark), and the holdout is run once. A miss burns the holdout; it is not re-run with tweaks. The earlier candidates above were run under a stricter form of the same idea (a one-shot OOS test with kill criteria declared in advance), and their workflow notes are preserved as written.

---

## Architecture

- **`ib_app.py`**: the core `IBApp` class, a combined `EWrapper`/`EClient` that is the single interface to IB Gateway. Market data, order events, and account state all flow through its callbacks.
- **`backtesting/`**: a custom event-loop engine (`engine.py`), not a vectorized library. Strategies are inventory-aware and path-dependent (signals depend on realized fills), which vectorized backtesters model poorly. Fills happen at the next bar's open (`SimBroker` in `broker.py`) to stay lookahead-safe. `portfolio.py` handles long/short accounting, and `metrics.py` computes Sharpe, drawdown, and win rate.
- **`strategy/`**: the strategy interface (`base_strategy.py::BaseStrategy`), a typed `OrderRequest` signal (`signal.py`), and a name-based registry (`registry.py`), so strategies are selected by config, not import. Strategies emit signals only; they never place orders.
- **`risk/`**: a pre-trade `RiskGate` built from independently unit-tested rules (kill switch, connection-liveness/stale-data guard, a latching daily loss limit, per-order size caps) that runs before any order reaches the broker. Kill-switch and daily-loss latches are persisted and shared across engine processes (`latches.py`, `python -m risk.latches`). Halts block new exposure, not exits: a `role="reduce"` order is first proven to only reduce the broker position, and only then allowed through. A daily position reconciliation (`reconciliation.py`) checks IBKR's reported position against the system's own recorded fills and trips the kill switch on any divergence, and an end-of-day invariant audit (`eod_checks.py`) alerts on bookkeeping gaps.
- **`run_live.py --instance <name>`**: the live loop, driven entirely by `config/strategies/<name>.toml` (strategy, symbols, bar size, IBKR client IDs). Every config in the directory is validated before any process starts, so a client-ID or symbol collision exits with code 78 instead of crash-looping. A `canary_*` instance must also set `paper_only` and have IBKR report a `DU` paper account back after connecting. The loop reconciles open orders with IBKR at startup (so a restart can't double an in-flight order), warms strategies up from cached bars through a `BarFeed` cursor, suppresses new opens while one is already working, reconnects with backoff when the connection drops, actively probes liveness (a quiet account pushes no updates), emits a heartbeat line every iteration, and runs the daily reconciliation.
- **`strategy/canary/`**, **`backtesting/parity.py`**: the two canary strategies and the nightly parity job, which replays a completed live day from the database with no broker connection and diffs the result against that day's recorded signal ledger. Any difference on a comparable bar raises a `parity_diff` alert.
- **`alerts/`**: Discord alerts from the choke points: kill-switch trip, hard order rejection, a reconnect that won't recover, an unhandled trading-loop exception, plus informational order-submitted and execution-received notices.
- **`database/`**, **`market_data/`**, **`orders/`**, **`contracts/`**: the supporting persistence and IBKR-interaction layers (SQLite in WAL mode with an explicit busy timeout and visible dropped writes) described in `docs/ARCHITECTURE.md` and `docs/DATA_MODEL.md`.

---

## Market data capture

Everything the system learns about the market is captured to disk once and replayed from there, so research, backtests and the live loop read the same bytes.

```mermaid
flowchart LR
    IBKR[("IBKR<br/>historical bars")]
    subgraph RAW["Vendor raw stores (research only, immutable)"]
        direction TB
        DBN["Databento<br/>CME definitions, statistics"]
        CBOE["Cboe VX history"]
        CAL["Treasury auctions, FOMC,<br/>CPI, payrolls, EIA"]
    end
    subgraph DB["paperstreet.db (SQLite, WAL)"]
        BARS["market_data_bars<br/>keyed by symbol, bar size, whatToShow"]
        LEDGER["strategy_signals, orders,<br/>executions, snapshots"]
    end
    FETCH["market_data/<br/>sequential fetch, pacing-safe,<br/>fail-fast on rejection"]
    FEED["BarFeed<br/>cursor + warm-up replay"]
    ENG["Live engine<br/>run_live.py"]
    BT["Backtest engine<br/>next-open fills"]
    PAR["Nightly parity job"]
    RES["Research studies<br/>research/killed/"]
    VAL["validate_cache<br/>cache vs fresh pull"]

    IBKR --> FETCH --> BARS
    BARS --> FEED --> ENG --> LEDGER
    BARS --> BT
    LEDGER --> PAR
    BARS --> PAR
    BT -. "same strategy code" .- ENG
    PAR -- "parity_diff alert" --> ALERT["Discord"]
    BARS --> VAL
    DBN --> RES
    CBOE --> RES
    CAL --> RES
    BARS --> RES
```

- **Bar cache.** `market_data/` wraps IBKR's `reqHistoricalData` (sequential, to respect the 60-requests-per-10-minutes pacing limit) and writes every bar to a `market_data_bars` table keyed on symbol, bar size and `whatToShow` (`TRADES` vs `ADJUSTED_LAST` never collide). Re-pulls overwrite on conflict, so a corrected bar replaces a stale one, and `python -m database.validate_cache` diffs the cache against fresh data field by field. Rejected requests fail fast with the IBKR error rather than waiting out a timeout. `python -m backtesting.data SYMBOL [bar_size] [duration]` fills the cache for offline backtests.
- **Live bar feed.** `market_data/bar_feed.py` keeps an intraday cursor over completed bars so the engine sees each bar exactly once, and replays trailing bars to warm a strategy up before its first live decision. Without a real-time subscription IBKR serves 5-minute bars about 11 minutes late, and the EOD checks are timed to absorb that.
- **Decision ledger.** Each live decision is written to `strategy_signals` alongside the orders, executions and account and position snapshots. That ledger is what the nightly parity job replays against, and it is what makes a live day auditable after the fact.
- **Vendor raw stores for research.** Paid or third-party data is pulled once into an immutable raw store and then derived from, never re-fetched: Databento definitions and statistics for CME futures (hashes recorded in a manifest), Cboe's per-contract VX history, ZN settlements, the Treasury auction and FOMC/CPI/payrolls calendars, EIA inventory releases, and a resumable IBKR daily pull for a 1,000-stock universe. The loaders live next to each candidate under `research/killed/`. The raw files themselves are not in this mirror.
- **Data-depth probes.** Before testing any hypothesis a candidate checks whether the data can support it. That is how `petroleum_status_drift` was parked on placeholder bars before a single return was computed (see above).

---

## Production deployment

The engine runs unattended on a small AWS VM, supervised by systemd, with monitoring on a separate box so that a dead process can't take its own death notice with it.

```mermaid
flowchart LR
    subgraph VM["AWS EC2 VM (us-east-1)"]
        GW["IB Gateway + IBC<br/>gateway-ibc.service<br/>paper account, localhost:4002"]
        ENG["PaperStreet engines<br/>paperstreet-engine@instance.service<br/>run_live.py, one per config"]
        TMR["trading-start / trading-stop timers<br/>Mon–Fri 07:30 / 15:30 CT"]
        DB[("paperstreet.db<br/>SQLite, WAL")]
        SSM["SSM Parameter Store<br/>(IBC password, webhook URL)"]
        BK["nightly backup timer"]
        ENG -- "ibapi (localhost)" --> GW
        ENG --> DB
        TMR -. "systemctl start/stop" .-> GW
        TMR -. "systemctl start/stop" .-> ENG
        SSM -. "instance role, at start" .-> GW
        BK -- "SQLite online backup" --> DB
    end
    subgraph PI["Raspberry Pi (home)"]
        JR["systemd-journal-remote"]
        DMS["dead-man's switch<br/>60s timer, schedule-aware"]
        JR --> DMS
    end
    IBKR[("IBKR")]
    S3[("S3<br/>versioned, write-only role")]
    DC["Discord"]
    GW <--> IBKR
    ENG -- "journal + heartbeat<br/>(journal-upload over Tailscale)" --> JR
    BK --> S3
    ENG -- "kill switch, rejection,<br/>stuck reconnect, crash" --> DC
    DMS -- "heartbeat loss / recovered" --> DC
```

- **Broker is the source of truth.** On every start and reconnect, positions and open orders are rebuilt from IBKR, never from local state. Local state is only a cross-check (the daily reconciliation).
- **One process per strategy.** A systemd template unit runs a `run_live.py` per enabled config, each on its own pair of IBKR client IDs. A nightly timer runs the parity job against the database.
- **Market-hours only.** systemd timers start Gateway and the engine at 07:30 and stop them at 15:30 America/Chicago, so nothing is connected through IBKR's nightly reset.
- **Host config is version-controlled** under `deploy/` (IBC `config.ini`, every systemd unit, journald drop-ins, the dead-man's switch). It is installed by copy, never symlink, and a daily drift check alerts when a host diverges from the repo. `.github/workflows/systemd-verify.yml` runs `systemd-analyze verify` on every unit file in CI.
- **Backups:** a nightly SQLite online backup of the live DB goes to a versioned S3 bucket (`scripts/backup_live_db.sh`), plus daily EBS snapshots.

Design and rationale: `docs/DEPLOYMENT.md`. What broke while building it and what each failure changed: `docs/DEPLOYMENT_INCIDENTS.md`. The account/service inventory: `docs/OPERATIONS.md`.

---

## Docs

- `ARCHITECTURE.md`: system design, threading model, data flow
- `BACKTESTING.md`: fill assumptions, lookahead-bias rules, benchmark attribution
- `DATA_MODEL.md`: schema and in-memory state
- `IBKR_NOTES.md`: API quirks, rate limits, error codes
- `STRATEGY.md`: the strategy interface contract and the instrument-universe constraint
- `UNIVERSE.md`: the tiered list of admissible instruments
- `RISK.md`: risk controls and known gaps (pre-live parameter values are redacted in this mirror)
- `DEPLOYMENT.md`, `DEPLOYMENT_INCIDENTS.md`, `OPERATIONS.md`: production deployment
- `RESEARCH_PROCESS.md`: how an idea goes from idea card to development, freeze, holdout, paper and live; the promotion bar and the trial ledger
- `ROADMAP.md`: what's built, what's next, and what was decided against
- `MULTI_STRATEGY_REFACTOR.md`: the multi-symbol strategy refactor (Phases 1–2 shipped, 3–5 parked)

---

## Tests

`tests/` covers the backtesting engine and parity job, the strategy contract and canary strategies, the risk gate, latches, reconciliation and EOD checks, IBApp callbacks (against a mocked `EClient`, no live Gateway needed), config validation, the live loop's warm-up, reconnect and order-reconciliation paths, Discord alerting, the market calendar and the database layer. Tests for killed candidates live in `tests/archive/` and are excluded from the default run.

```bash
pip install -r requirements.txt -r requirements-research.txt   # plus ibapi 10.x from IBKR's TWS API download
pytest                         # default run, no broker connection needed
pytest tests/archive           # tests for the killed candidates
```
