# Roadmap

A living record of what's built, what's actively in progress, and what's been decided against.
Update this file as decisions are made. The "Decided Against" section is as important as the rest.

---

## Working

Things that are functional and reasonably reliable. One entry per component: what exists, where
it lives, and which doc covers it.

- **IBApp core** — combined `EWrapper`/`EClient`, reader thread, thread-safe order IDs; IBKR
  callbacks persist through `_persist`, which queues failures for alerting and resync instead of
  dropping them. `ib_app.py`. (see `ARCHITECTURE.md`, `DATA_MODEL.md`)
- **Account and position state** — `self.account`/`self.positions` from `updateAccountValue`/
  `updatePortfolio`, with account and position snapshots written to the DB. `ib_app.py`,
  `research/session.py`. (see `DATA_MODEL.md`)
- **Order lifecycle tracking** — `orderStatus`/`execDetails`/commission reports persisted;
  `REJECTED` recorded from `error()` for submission-time rejections; correlation by `ib_perm_id`
  first, then `(client_id, ib_order_id)`; foreign-callback filtering; startup `reqOpenOrders`
  reconciliation and `openOrder` self-heal. `ib_app.py`, `database/trading.py`,
  `orders/order_handler.py`. (see `DATA_MODEL.md` → `orders`)
- **Historical data and bar cache** — `reqHistoricalData` behind `MarketDataService`, with
  `whatToShow` configurable end-to-end, `formatDate=2` for intraday, an overwrite-on-conflict
  `market_data_bars` cache, and `python -m database.validate_cache`. `market_data/`,
  `database/market_data.py`. (see `IBKR_NOTES.md`, `DATA_MODEL.md`)
- **Strategy framework** — `BaseStrategy`/`BaseQuotingStrategy` with a multi-symbol interface
  (`on_bars`, single-symbol `on_bar` dispatch), typed `OrderRequest`, name-based registry,
  `harness`/`warmup_bars`/`decision_state()` hooks, and a contract test. `strategy/`.
  (see `STRATEGY.md`)
- **Backtesting harness and benchmarks** — config-driven `run_backtest`, cache-first data,
  `SimBroker` next-open fills with costs, long/short `Portfolio`, metrics; `buy_and_hold` and
  `timing_sma` benchmarks. `backtesting/`, `strategy/benchmarks.py`. (see `BACKTESTING.md`)
- **Nightly parity/oracle job** — replays each harness instance's trading day from the DB and
  diffs it against the live `strategy_signals` ledger; `parity_diff` alert in strict mode.
  `backtesting/parity.py`, `paperstreet-parity.timer`. (see `BACKTESTING.md`)
- **Live engine** — `run_live.py --instance <name>` driven entirely by
  `config/strategies/<name>.toml`; every config is validated before start (exit 78 on failure);
  canary instances must pass the paper-account guard. `run_live.py`, `utils/engine_config.py`.
  (see `STRATEGY.md`)
- **Live-loop execution layer** — `BarFeed` intraday cursor, warm-up, working-order guard, DB-driven
  cancel scheduler, and a per-bar signal ledger. `run_live.py`, `market_data/bar_feed.py`,
  `orders/order_handler.py`. (see `STRATEGY.md` → Live-Loop Execution, `ARCHITECTURE.md`)
- **Connection-loss recovery** — in-process reconnect with backoff for both connections.
  `research/session.py::Session.reconnect`, `run_live.py::reconnect_with_backoff`.
  (see `ARCHITECTURE.md` → `ib_app.py`)
- **Pre-trade RiskGate** — kill switch, connection-liveness guard, latching daily loss limit,
  per-order caps; latches persisted and shared across processes, with a `python -m risk.latches`
  CLI. Halts block opens, not exits: a `role="reduce"` order validated against the broker
  position and working reduces passes the kill switch, the loss-limit latch, a failed latch read
  and a stale heartbeat. `risk/`. (see `RISK.md`)
- **Daily position reconciliation and EOD invariant checks** — broker position vs. recorded
  fills (trips the kill switch on divergence), plus a once-daily intraday bookkeeping audit (alerts
  only). `risk/reconciliation.py`, `risk/eod_checks.py`. (see `RISK.md`)
- **SQLite multi-writer hardening** — explicit busy timeout, visible dropped writes, single
  migration runner, and a pre-committed Postgres escalation threshold. `database/db.py`.
  (see `DATA_MODEL.md`)
- **Canary harness strategies** — `canary_metronome` (SPY) and `canary_zrevert` (QQQ), running
  on the paper account Mon-Fri. `strategy/canary/`, `config/strategies/`.
  (see `STRATEGY.md` → Canary Strategies)
- **VM + Pi paper-trading deployment** — EC2 VM runs Gateway+IBC and one systemd
  `paperstreet-engine@<instance>` per enabled config, on a market-hours start/stop schedule
  (`scripts/start_engines.sh`); the Pi receives shipped logs and runs a manifest-driven dead-man's
  switch; Discord alerting; nightly DB backups to S3 and daily EBS snapshots; host config
  version-controlled under `deploy/` with drift detection. Paper-only; going live is out of scope
  (see Decided Against). (see `DEPLOYMENT.md`, `OPERATIONS.md`)
- **Logging** — centralized via `utils/log_config.py`; `setup_logger(__name__)` pattern.

---

## In Progress

Things actively being built or recently started.

Nothing currently in progress.

---

## Backlog

Prioritized things not yet started.

- **Live futures support** — CBOT/CBOE/CME contracts in the IBKR layer, position keying by
  conId, live roll, and a point-in-time event-calendar input at runtime. Deferred until a futures
  candidate passes research stage 4; the two futures candidates so far (`vix_roll_carry`,
  `treasury_auction_cycle`) were both dropped before needing it.
- **Real-time API market data subscription** — without one, every 5-minute bar arrives ~11
  minutes after it closes (`IBKR_NOTES.md` → Historical Bar Delay). The canary EOD flatten is
  keyed to the 15:35 bar and the EOD check runs at close + 20 min to absorb that; a subscription
  would remove the delay and let both be tightened (`FLATTEN_MINUTES_BEFORE_CLOSE`,
  `EOD_CHECK_MINUTES_AFTER_CLOSE` in `utils/market_calendar.py`), and any strategy that needs
  timely entries cannot go live without it.
- **Cash reconciliation** — daily *position* reconciliation is done (see Working). Cash needs a
  local ledger (starting balance + every fill's proceeds − commissions) independent of IBKR's own
  reported `cash_balance` to compare against; no such ledger exists today (see `RISK.md` → Known
  Gaps).
- **`positions/` module** — position query helpers wrapping `ib_app.get_position()`
- **Live market data subscription wiring** — `market_data/` currently only supports historical
  bar fetch (`reqHistoricalData`); no `reqMktData`/streaming subscription exists. Needed for any
  strategy or monitoring path that requires real-time ticks rather than bar-close polling.
- **Aggregate / max-exposure risk check** — a buying-power / max-portfolio-exposure check and a
  per-symbol aggregate-exposure cap, enforced as pre-order checks alongside the existing RiskGate
  rules. Per-symbol exposure across strategies is a *derived view* — the sum of the
  already-signed, broker-authoritative `self.positions` — surfaced through the `positions/` helper
  above, not a new state store on `IBApp`. Acceptance: exposure to a symbol held by two strategies
  sums correctly, and an order that would breach the per-symbol cap is rejected. Required before
  any basket reaches paper trading. (see `RISK.md` → Known Gaps)
- **Extend the market calendar** — add 2028 NYSE holidays/early closes to
  `utils/market_calendar.py` before the end of 2027 (see `RISK.md` → Known Gaps).
- **Confirm Gateway's Master API Client ID** — read it from the Gateway GUI (VNC) or run a
  two-client callback test. Low priority: `IBApp._is_foreign_callback` makes either answer safe;
  this only removes an unknown (see `IBKR_NOTES.md` → Client ID).
- **Backtesting: quoting family** — event-replay backtester for `BaseQuotingStrategy`
  (settlement/estimate stream, not OHLCV bars); the bar-family harness is built (see Working)
- **Multi-symbol / portfolio backtester** — a portfolio-level extension (or sibling) of the
  bar-family engine that holds a *basket* of instruments under one cash/risk account:
  portfolio sizing across instruments (inverse-vol weighting, vol-targeting), point-in-time
  vol estimation, and cross-instrument accounting. Concretely: the engine calls `on_bars` with a
  multi-symbol bar dict and `Portfolio` accounts per-symbol positions under one cash account
  (`SimBroker` already fills a per-bar order list). Acceptance: existing single-symbol backtests
  reproduce identical metrics, and a 2-symbol stub runs end-to-end. The live side has the same
  limit — `run_live.py::load_instance_config` rejects a multi-symbol config and each engine
  process drives one symbol — so multi-symbol live driving belongs to the same build. Gated on a
  multi-symbol candidate clearing research Stage 0. **Hard prerequisite for any cross-sectional
  / diversified strategy** — the current engine is single-symbol / one-instance (`STRATEGY.md`),
  so a basket sized as a single portfolio cannot be expressed or validated. The diversified-trend
  research that was validating this need in vectorized notebooks was **killed at Step 3** (see
  Decided Against / Parked) before reaching the point of exercising this engine, so this item is
  unblocked by no active research and stays a backlog build for whenever the next
  cross-sectional/basket candidate needs it. Stays the custom engine (extended), consistent with
  "Decided Against: third-party / vectorized backtesters."
- **Secrets manager (Windows box only)** — the Windows-side Gateway+IBC still keeps the paper
  password in plaintext in a local IBC `config.ini` outside the repo, acceptable since it's local
  to a single-user box and out of the repo. The VM reads its secrets from AWS SSM Parameter Store
  (SecureString) via its instance IAM role, per `DEPLOYMENT.md` §3.3. Not worth porting back to the Windows box — it's being superseded by the
  VM, not kept long-term.
- **CI/CD + deploy pipeline** — no automated path from commit to running host exists today; code
  reaches the box by hand (see the manual deploy checklist in `DEPLOYMENT.md` §5.3). Scope: CI that runs `pytest` (excluding the
  TWS-dependent `market_data/test_market_data.py`, which is kept in the private repo only) on every push/PR; a repeatable deploy step
  (pinned commit/tag → host, restart the service, confirm the heartbeat) with a one-command
  rollback to the previous tag; and AWS resources defined as IaC (CDK or CloudFormation) instead
  of hand-clicked in the console. Deploys should be gated to outside market hours, consistent with
  the market-hours-only decision (`DEPLOYMENT.md` §9). Tool choice (GitHub Actions vs.
  CodePipeline) is open. One narrow slice exists on GitHub Actions: the
  `systemd-verify` workflow lints every `deploy/*.service`/`*.timer` unit file with
  `systemd-analyze verify` on push/PR (see `DEPLOYMENT.md` §5.3). Still no `pytest` CI, no
  automated deploy step, and no IaC — this only catches a broken unit file before it reaches a
  host.
- **AWS tagging policy** — define before creating AWS resources, not after, so nothing ends up
  untagged. Minimum tag set to decide: `Project=PaperStreet`, `Environment` (`paper` / `live`),
  `Owner`, `ManagedBy` (`cdk` / `manual`), and optionally `CostCenter`/`Component`. Apply it
  through IaC stack-level tags so it happens by default. Activate the tags as cost allocation tags
  in Billing so spend can be broken down by project/environment. Optionally enforce with an AWS
  Organizations tag policy or an AWS Config `required-tags` rule. Separating `paper` and `live` by
  tag (and ideally by account) also sets up IAM scoping later.
- **Auto warm-up for daily-bar instances** — intraday instances already replay `warmup_bars`
  trailing bars before the live cursor starts (`run_live.py::warm_up_strategy`); a daily-bar
  instance still relies on its own `on_start()`. Extend the same DB-first replay to daily bars.
- **Research parameter sweeps on the custom engine** — thin grid-search wrapper that loops
  `run_backtest()` over a parameter grid (optionally multiprocessed), feeding the research
  workflow. Built on the custom engine rather than a vectorized library so sweeps honor the
  same inventory-aware, path-dependent fills as validation (see Decided Against). Output is
  candidate parameter sets that must still pass a single `run_backtest()` before paper trading.
- **Portfolio-level backtest evaluation** — combine equity curves across independent
  single-symbol backtests to compute portfolio Sharpe, combined drawdown, and cross-strategy
  correlation. Much lighter than the multi-symbol backtester above (post-processing on
  independent results, not a new engine); deferred until a second strategy reaches production.
  When it moves to true shared-cash replay, build it on the multi-symbol backtester's
  `Portfolio` (generalized to take more than one strategy's order stream), not a parallel
  accounting implementation. Must exclude harness (`canary_*`) instances, whose PnL is a
  by-product of exercising order flow (`STRATEGY.md` → Canary Strategies).
- **Capital allocation across strategies** — explicit framework for splitting account equity
  across multiple concurrently live strategies (see `STRATEGY.md` → Multi-Strategy Operation).
  Allocation is implicit today; deferred until more than one strategy reaches paper trading.
  Must exclude harness (`canary_*`) instances, same as portfolio evaluation above.
- **Bar-schema contract** — pin the canonical bar dict (`DATA_MODEL.md` → Bar) as the one shape
  every data source must produce, test-enforce it, and add a `source` column to
  `market_data_bars`, so a second data source (e.g. Databento) conforms to it rather than
  changing strategy code. Interface only, no ingestion. Unneeded until a second source is in view.
- **Multi-leg atomicity policy** — decide what happens when one leg of a basket entry is
  rejected: unwind the filled legs, hold and alert, or retry. `trades.status` already reserves
  `partial`/`broken` for this; nothing emits them yet.
- **Disjoint-universe rule for baskets** — decide whether `STRATEGY.md`'s "concurrent strategies
  trade disjoint symbol universes" rule is dropped in favor of aggregate-exposure accounting
  (needs the exposure check above) or kept for single-symbol strategies and waived only within
  the basket family. A deliberate `STRATEGY.md` edit, made when basket work starts.
- **Basket-family prerequisites (unscheduled)** — borrow-cost and dividends-on-shorts cost
  modeling; Databento ingestion, parquet store, and corporate-action pipeline; a point-in-time
  universe builder with permanent-identifier keying; and the optimizer stack (numba simulation
  kernel, clustering, Johansen/Box-Tiao seeding, NES/CMA-ES, walk-forward). None is started; each
  waits on a basket candidate clearing research Stage 0.
- **VM DB backup restore test** — the nightly VM→S3 `paperstreet.db` backup (`DEPLOYMENT.md` §6.4)
  has never actually been restored. A backup that's never been restored isn't a backup: pull a
  backup object down from S3, restore it to a scratch path, and confirm it opens and passes
  `PRAGMA integrity_check` with the expected row counts. Not urgent while the paper soak keeps
  producing fresh, restorable backups nightly — low priority until something actually depends on a
  restore working.

---

## Decided Against / Parked

Things considered and explicitly not being pursued, with the reason.

| Item | Decision | Reason |
|---|---|---|
| Java (v1 architecture) | Abandoned | Rewriting in Python for development speed and ecosystem (pandas, numpy, Jupyter) |
| HFT / sub-second strategies | Out of scope | Infrastructure (Python, IBKR API) not suited to it; not the goal |
| Tick-level order book data | Not pursuing | Overkill for mid-frequency; IBKR's Level 2 data is expensive and adds complexity |
| `spy_short_reversal` candidate (Connors RSI(2)<10 + SMA(200)) | **Parked at §7 OOS (2026-06-14)** | Passed IS (§4) and the §5 plateau check, but **failed the binding OOS gate**: 2015+ Sharpe 0.52 does **not** beat the timing-only baseline (0.63) or buy-and-hold (0.70) on the committed risk-adjusted metric — net of high realized cash rates, both conventions. The reversion entry adds nothing OOS; it's a 200-day timer with extra steps. Predicted crowding decay of a heavily-published system (notes §1). One-shot honored — no re-tune. The *code* and the 200-day timing overlay survive; the *reversion signal* does not. See `research/killed/research_notes/short_reversal_strategy_notes.md` §7; code + readouts in `research/killed/spy_short_reversal/` (`oos_backtest.py` is the one-shot). The `buy_and_hold`/`timing_sma` benchmarks and the `whatToShow`-configurable, rf-aware cost-equal comparison harness built alongside it are general infra that outlive the candidate (see Working). |
| Intraday conditional strategy (QQQ 5-min, conditional on regime) | **Stopped at Step 3 EDA (2026-06-19)** | 224,552 5-min bars loaded from IBKR (2014-01–present), IS = 2015–2021 / OOS = 2022–2025 committed before looking. **Step 3 EDA rejected H1 in-sample**: non-monotonic conditional cross-tab with every bucket \|t\| < 1.3, an overnight-gap-momentum confound, and tail-sign inversion across the 30/60/90-min windows. No backtest run; OOS never opened; no pivot. The Step-2 data infra + `eda.py`'s point-in-time intraday-feature scaffolding are reusable. See `research/killed/intraday_conditional/`, `research/killed/research_notes/intraday_conditional_strategy_notes.md`. |
| Overnight drift (SPY close→open, flat intraday) | **Stopped at Step 3 (2026-06-19)** | Gross overnight Sharpe (0.50) beats B&H (0.41), but **net of turnover costs (1 bp RT × 252 days/yr ≈ 2.5%/yr), Sharpe drops to 0.27 — does not beat B&H**. Failure is structural cost asymmetry, not decay or tail risk. OOS never opened. Data infra (SPY TRADES 8402 bars + IBKR-derived dividend calendar) and the `eda.py` excess-return-decomposition scaffolding are reusable. See `research/killed/overnight_drift/`, `research/killed/research_notes/RESEARCH_WORKFLOW_overnight_drift.md`. |
| Diversified trend on CME futures (8-leg TSMOM, $5M capital) | **Killed at Step 3 (2026-06-21)** | A drought-core confirmation (2016–2019, the regime closest to the expected 2024–2028 forward environment) showed basket net Sharpe of just 0.019 (worst DD −21.57%) vs. 0.481 over the full gate window — the 2011–2015 secular block (Abenomics / EZ-bond-bull) is 98% of base-case P&L, and the basket's edge over the single best leg (6J, 0.429) was only +0.052, within noise. Parameter sweep never started; OOS never opened (quarantined). Trend-as-premium is not refuted — this 8-leg single-lookback daily-resized design at $5M is. Code preserved, not deleted. See `research/killed/research_notes/RESEARCH_WORKFLOW_diversified_trend.md`. |
| Basket stat-arb Stage-0 candidate (clusters A/B/C/D) | **No genuine basket cleared gates (IS only, 2026-06-17)** | Only Cluster A passed the structural gates (ADF, half-life, weight-stability), but its Box-Tiao eigenvector collapsed onto the embedded GOOG/GOOGL dual-class hedge rather than a genuine 4-name edge, with tiny net P&L that turns negative under cost stress. Clusters B/C/D failed on half-life (24–84d, outside the 2–15d target) and/or weight-stability. OOS never opened — moot with no gate-clearer. The Stage-0 primitives (Johansen/Box-Tiao weights, screens, cost-aware sim) remain reusable discovery tooling for future clusters. See `research/killed/basket_statarb/`, `research/killed/research_notes/RESEARCH_WORKFLOW_basket_statarb.md`. |
| Multi-symbol engine work (N-symbol backtester, exposure aggregation, bar-schema contract) | **Parked (2026-07-29)** | Gated on a basket (or other multi-symbol) candidate passing research Stage 0. The basket stat-arb candidate didn't (see above row), so there is nothing to build them for. The multi-symbol strategy interface and `trades`/`trade_group_id` accounting exist (see Working → Strategy framework). Not abandoned: scopes and open decisions are the Backlog entries "Multi-symbol / portfolio backtester", "Aggregate / max-exposure risk check", "Bar-schema contract", "Multi-leg atomicity policy", "Disjoint-universe rule for baskets", and "Basket-family prerequisites". |
| Petroleum status drift (CL/MCL, EIA inventory-surprise event drift) | **Parked at Step 2, G0 data-depth gate FAILS (2026-08-25)** | H1 never tested — this is a data-depth block, not a rejected hypothesis. A CONTFUT max-duration pull nominally spans 2018-01-24 → present (2,116 bars), but 73% of that (everything before 2024-09-17) is degenerate placeholder data (`open==high==low==close`, `volume==0`), most likely a missing NYMEX energy historical-data entitlement on this account — confirmed via 2020-04-20 (the negative-settle day) reading a flat positive $38.83. Real usable CL depth is 2024-09-17 → present, only **101 EIA events**, below the pre-committed 200-event G0 floor. Individual dated FUT contracts don't help either — they only resolve ~12–13 months back on this account. EIA event data (2,290 releases, 1982–2026) and MCL contract specs are fully sourced and reusable. Concrete unblock: a NYMEX-energy data-subscription upgrade (or alternate vendor) to clear real CL depth past ~200 events. See `research/killed/petroleum_status_drift/`, `research/killed/research_notes/RESEARCH_WORKFLOW_petroleum_status_drift.md`. |
| `stress_residual_reversal` (beta-neutral residual reversal on 1,000 liquid US common stocks, VIX-percentile exposure ramp, SPY hedge) | **Killed at in-sample, Step 4 (2026-10-14)** | Primary cell (n=3, h=5), 2006-10 to 2021-12, full idea (ramp, vol-scaled sizing, SPY hedge, pre-declared costs): net Sharpe 0.05, max drawdown -24.7%, 2x-cost Sharpe -0.35, deflated Sharpe 0.25 on 14 trials, slope raw p 0.09. The unsized book (Sharpe 0.37) was carried by 2008 and 2020 and failed the trial-adjusted gates; it did not survive sizing and the hedge. OOS (2022+) never opened. The IBKR daily pull, universe build, and `signal_study.py` engine remain as reusable tooling; the ~$22 quote pull was never bought. See `research/killed/research_notes/RESEARCH_WORKFLOW_stress_residual_reversal.md` sections 5.4 and 5.5. |
| `vix_roll_carry` (short VXM when the held VIX future's daily roll-down exceeds a threshold; insurance premium) | **Dropped after failing the holdout (2026-10-14)** | Frozen `N_min` 10, θ 0.15, 4 VXM at $75k. Development 2007-04 to 2020: net Sharpe 1.11, deflated 0.99 on 8 trials, max drawdown −4.6%, beat the unconditional short (0.28, −43%). Holdout 2021 to 2026-09: Sharpe 0.15 against a pre-committed ≥ 0.55, while the unconditional short earned 0.69. Sharpe fell in every period (1.9, 0.75, 0.15); costs went from $68 to $17 break-even per side. Reusable: Cboe VX raw store and loader, VX margin history, study engine, IBKR VXM contract probe. See `research/killed/research_notes/RESEARCH_WORKFLOW_vix_roll_carry.md` section 5.1. |
| `treasury_auction_cycle` (short ZN into Treasury coupon auctions, long after; dealer-inventory concession) | **Dropped at stage 3 (2026-10-15)** | Development 2010-06 to 2021-06, 1 ZN on $75k, $10.06 per side: net Sharpe -0.40 to +0.07 across the 9 pre-committed configs (primary k = 2: -0.35, +0.02, -0.22), best mid-cluster cell 0.17 and 0.02 at 2x cost. The end-of-month cluster lost everywhere (ZN rallies about $55 a day in the last third of the month; H-10). One declared refinement (size above trend, refunding months) pointed the wrong way, and the stop rule (net Sharpe >= 0.30) dropped it. 33 trials counted; holdout (2021-07 onward) never opened. Reusable: Treasury auction calendar loader (nominal-tenor classifier, cluster grouping), ZN raw store and settlement-based front series, macro release calendar (FOMC, CPI, payrolls), study engine with placebo controls and a ledger guard. See `research/killed/research_notes/RESEARCH_WORKFLOW_treasury_auction_cycle.md` 3.1 and 3.2. |
| Options strategies | Parked | Infrastructure not built; consider after equities are working end-to-end |
| Multi-account support | Parked | Single personal account for now; `reqAccountUpdates` only supports one subscription at a time anyway |
| External broker / exchange | Not planned | IBKR is the broker; no plans to add Alpaca, Tradier, etc. |
| Real-time dashboard / UI | Not planned | Logging + DB queries are sufficient for monitoring at this stage |
| Third-party / vectorized backtesters (vectorbt, backtrader, zipline, backtesting.py) | Not planned | Every such library imposes its own strategy API, breaking the live/backtest parity that the custom `on_bar`/`OrderRequest` contract exists to guarantee. Vectorized engines (vectorbt) also assume signals are independent of realized inventory — but **all PaperStreet strategies are inventory-aware** (position-gated, e.g. `position < max_position`), which is path-dependent and exactly what those engines model poorly. The custom engine stays the single source of truth. |
| Pre-live gate + live cutover | **Out of scope for now** | The VM+Pi infrastructure (see Working) is paper-only. Whether/when to go live is a trading-side decision (strategy validation, capital allocation) that Kyle owns and iterates on separately. Not abandoned as a future possibility, just not currently in scope. |
