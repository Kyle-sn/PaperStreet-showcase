# Regime Branch — Workflow Addendum Template (regime candidates only)

Copy-in variant blocks for a `RESEARCH_WORKFLOW_<name>.md` whose thesis is **explicitly
regime-conditional**. These blocks are an **opt-in branch** on the standard workflow, not a
replacement for it. A non-regime candidate's workflow doc does **not** include them, and the
process in `docs/RESEARCH_PROCESS.md` remains the default path for every other candidate. See
`docs/STRATEGY.md` → "Regime-Switching and Adaptive Strategies" and `docs/BACKTESTING.md` →
"Validation methods" for the rationale.

**Stage numbering** follows `docs/RESEARCH_PROCESS.md`: 1 Idea card · 2 Data and split ·
3 Develop · 4 Freeze · 5 Holdout · 6 Paper · 7 Live. Insert each block under its stage. Workflow
docs written before that process (all killed or parked candidates) use an older 9-step
numbering and are kept as they are.

---

## Under **Data and split** (stage 2)

> **[REGIME BRANCH]** Before enumerating the candidate universe, confirm every instrument —
> including the regime detector's exogenous variable, not just the in-regime signal's
> instruments — clears `docs/STRATEGY.md` → "Instrument Universe Constraint": ETFs/ETNs or
> listed futures only, explicitly enumerated in this doc with rationale and a verified listing
> history over the full development and holdout window. A detector keyed to a screened or single-name series
> carries the same survivorship bias as the signal it gates.
>
> Additionally, confirm every instrument (detector and signal alike) is drawn from
> `docs/UNIVERSE.md` Tier 1 or Tier 2. Tier 1 needs no further comment. Any Tier 2 instrument
> requires its listed caveat addressed in writing, here, before stage 2 completes — not deferred
> to the backtest. An instrument absent from `UNIVERSE.md` entirely, or listed in Tier 3, is not
> admissible without first amending `UNIVERSE.md` per its "Adding to this document" section.

---

## Under **Develop** (stage 3)

> **[REGIME BRANCH]** This candidate is regime-conditional, so the signal step has two
> objectives, kept separate:
>
> - **Regime detector.** Variable: `<exogenous variable — e.g. close vs SMA(long), trailing
>   realized vol percentile, term-structure sign>`. Threshold: `<value>`, set from
>   `<structural/economic argument>` and **committed here before any conditional backtest**.
>   States: `<≤3, named>`. Prefer not to grid-search the detector against conditional Sharpe; see below.
> - **In-regime signal.** `<≤2–3 parameters>`. Same simplicity bar as any default candidate.
>
> Prefer a detector pinned by the structural argument before looking at conditional
> performance. If you do search it, log every detector configuration in the ledger: each one
> repartitions the data, so detector searches inflate the trial count faster than signal
> searches do.

---

## Under **Develop** (stage 3), validation

> **[REGIME BRANCH]** Validate with **walk-forward / purged CPCV inside the development
> data**, not a single pooled backtest. Required reporting:
>
> - Per-*episode* performance (each distinct occurrence of each state), not a pooled
>   per-regime Sharpe — and the count of episodes behind each estimate.
> - Which folds actually contained each state (a fold with zero instances of a state says
>   nothing about it).
> - The **unconditional** strategy as the binding benchmark: same base signal run always-on,
>   through the same engine/costs. The gated version must beat it net of the gating turnover.
>   Beating buy-and-hold / cash while failing to beat unconditional ⇒ the gate did nothing.
> - Purge/embargo applied if and only if labels overlap (state this explicitly either way).

---

## Under **Freeze** (stage 4)

> **[REGIME BRANCH]** Report the **deflated Sharpe** of the selected candidate with N including
> the detector search (detector configs × signal configs), not just the in-regime signal grid.
> The holdout in stage 5 is still run once on the frozen configuration.
