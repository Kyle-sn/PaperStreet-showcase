# Trial ledger: stress_residual_reversal

Every parameter, universe, and detector variant evaluated is recorded here with its count. The
ledger feeds the deflated Sharpe calculation (workflow section 3.1). Add a row before looking at
a result, not after.

"Touched returns" means a signal-to-forward-return quantity was computed. Universe and data
checks that use only dollar volume, validity masks, and listing dates are logged for completeness
but count as zero return-trials.

| # | Step | Variant evaluated | Parameters | Touched returns | Counts toward deflated Sharpe |
|---|---|---|---|---|---|
| 1 | 2.7 universe check | Rule-qualifying disappearances, daily-close cache | K=600, price floor $10, 252-day history (504 infeasible on cache), monthly rebalance, no type filter, no beta tercile | No | No (descriptive, informs the survivorship haircut only) |
| 2 | 2.7 data check | Dollar-volume continuity across splits | 10-session windows around 234 split events, median dollar volume >= $20M | No | No |
| 3 | 2.6 type check | IBKR `stockType` over the top-600 cache pool at 2026-07-01 | K=600, price floor $10, 252-day history | No | No |
| 4 | 2.6 reconciliation | IBKR vs cache closes on 14 fixed split/dividend names | 2024-07 to 2026-07, `TRADES` vs `close_split`, `ADJUSTED_LAST` vs `close_adj` | No (levels only, no forward returns) | No |
| 5 | 3.2 scope | Cost-calibration sample (219 VIX-chosen days x 49 COMMON-only names) | stress: VIX 252d pct >= 0.90 (87); mid 0.5-0.9 (45, seed 0); calm <= 0.5 (87, seed 0); every 12th always-listed common by liquidity rank | No (VIX and liquidity only) | No |
| 6 | 2.1.1 pool build | Candidate pool and IBKR volume basis | top 1,000 COMMON by peak cache 252d median dollar volume; IBKR `close x volume` rank | No (types, listing and volume only) | No |
| 7 | 2.1 universe mechanics and full build | Rules 3-8 on IBKR panels; cache-overlap agreement with history shortened to 252 (mechanics test only) | K=600, tercile, beta window 252 | No (trailing beta only, no forward returns); Jaccard 0.78-0.85 | No |
| 8 | 5.2 / 10.2 in-sample, run | N1 baseline, N2 slope and the rule on the primary cell, then the 9-cell surface | n=3, h=5 primary; n in {1,3,5} x h in {3,5,10}; ramp 50th-90th; IS 2006-10 to 2021-12-31 | Yes | Yes: 9 cells (the primary is one of them), logged here before the first run |
| 9 | 6 / 10.2 P4 ramp sensitivity, run | Ramp endpoints perturbed one at a time on the primary cell | start 40th and 60th, end 80th and 95th (4 runs) | Yes | Yes: 4 |
| 10 | 10.3 sizing and hedge, run | Primary cell with vol-scaled sizing (21d, 6% target, cap 1) and SPY hedge (10% trigger, reset to neutral, 2 bps) | n=3, h=5; ramp 50th-90th; IS | Yes | Yes: 1 |

## Trial count

Return-touching trials so far: **14** (rows 8 to 10: the 9 grid cells, the 4 ramp runs and the sized and hedged primary cell, each run once on the in-sample window; the 2x and 3x cost runs of the primary cell are section 8 stress of the same configuration, not new trials).

Pre-committed single values (alternatives are sensitivities, at most two per parameter, each a
trial when run): K 600; beta window 252; tercile; monthly cadence; price floor $10; history 504
days; market proxy SPY; VIX ramp 50th to 90th percentile; lookback n in {1, 3, 5} and hold h in
{3, 5, 10} (9 cells, all logged when evaluated).
