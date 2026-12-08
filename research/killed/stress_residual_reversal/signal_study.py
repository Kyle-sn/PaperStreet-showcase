"""
Signal study for stress_residual_reversal (workflow sections 4, 5 and 10.2): residual-reversal
book, VIX exposure ramp, pre-declared cost model, interaction regression.

Importing this module touches no returns. `Study.run` computes P&L, so every call on real data
is a return-touching trial: log it in TRIAL_LEDGER.md first. The in-sample guard (`IS_END`)
refuses any window that reaches 2022 unless `oos=True`, which is reserved for the frozen one-shot.

Conventions (all declared in the workflow note):
- Signal at the close of t. Beta is through t-1 (rolling_beta); the VIX percentile rank used is
  the t-1 rank. Fills are market-on-open: entry at open t+1, exit at open t+1+h.
- Overlapping cohorts: each day's book is 1/h of the notional, held h days, so the average book
  is gross 1 and the result does not depend on which day of an h-cycle you start. Costs are
  per-side bps on traded notional, so clip size does not enter; weights are fixed-notional.
- A day's P&L is open-to-open, so it uses open[d+1]; the window therefore ends one calendar day
  before `end` and never touches a price after it.
- `x` is the exposure actually run (the ramp for the rule, 1.0 for the unconditional baseline);
  `s` is the ramp value, which drives the half-spread in both cases.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy.stats import norm

from research.killed.stress_residual_reversal.primitives import (
    beta_neutral_weights,
    cumulative_residual,
    exposure_scale,
    residual_returns,
    rolling_beta,
    trailing_percentile_rank,
)

IS_END = pd.Timestamp("2021-12-31")
N_PER_SIDE = 10
PRIMARY = (3, 5)  # (n, h): the one cell the gates are judged on (workflow 10.2 P1)
GRID_N, GRID_H = (1, 3, 5), (3, 5, 10)

COMMISSION_BPS = 1.4
ALLOWANCE_BPS = 3.0
SPREAD_CALM_BPS = 1.0
SPREAD_STRESS_BPS = 4.0
BORROW_PER_YEAR = 0.005
LONG_FAIL_P, LONG_LOSS = 0.010, 0.60     # survivorship haircut, longs (workflow 10.1 item 10)
SHORT_ACQ_P, SHORT_POP = 0.015, 0.25     # survivorship haircut, shorts
ACTIVE_SCALE = 0.25
DAYS = 252
VOL_TARGET, VOL_WINDOW = 0.06, 21   # workflow 10.3: sizing target and window, fixed not tuned
HEDGE_BOUND = 0.10                  # |net beta-dollars| / gross that triggers a SPY reset
HEDGE_COST_BPS = 2.0                # per side on SPY notional


def side_cost_bps(s: pd.Series, mult: float = 1.0) -> pd.Series:
    """Per-side cost at ramp value s: 5.4 bps at s=0 rising to 8.4 bps at s=1, times `mult`."""
    return mult * (COMMISSION_BPS + ALLOWANCE_BPS + SPREAD_CALM_BPS
                   + (SPREAD_STRESS_BPS - SPREAD_CALM_BPS) * s)


def signal_weights(score: pd.DataFrame, beta: pd.DataFrame, eligible: pd.DataFrame,
                   n_per_side: int = N_PER_SIDE) -> pd.DataFrame:
    """Beta-neutral, gross-1, equal-weighted book per signal day over the eligible names.
    Days without 2*n_per_side scored, beta-bearing eligible names get an empty book."""
    out = pd.DataFrame(0.0, index=score.index, columns=score.columns)
    for t in score.index:
        el = eligible.loc[t]
        if not el.any():
            continue
        names = el.index[el.to_numpy()]
        try:
            w = beta_neutral_weights(score.loc[t, names], beta.loc[t, names], n_per_side)
        except ValueError:
            continue
        out.loc[t, w.index] = w
    return out


def book_from_signals(w: pd.DataFrame, h: int) -> pd.DataFrame:
    """Daily holdings: the signal at the close of t is held on days t+1 .. t+h at 1/h notional."""
    return sum(w.shift(1 + k) for k in range(h)).fillna(0.0) / h


def newey_west_slope(y: pd.Series, x: pd.Series, lags: int = 10) -> dict:
    d = pd.concat([y, x], axis=1).dropna()
    fit = sm.OLS(d.iloc[:, 0], sm.add_constant(d.iloc[:, 1])).fit(cov_type="HAC", cov_kwds={"maxlags": lags})
    slope, p2 = float(fit.params.iloc[1]), float(fit.pvalues.iloc[1])
    return dict(slope=slope, t=float(fit.tvalues.iloc[1]), p_one_sided=p2 / 2 if slope > 0 else 1 - p2 / 2,
                n=len(d))


def deflated_sharpe(sr: float, n_obs: int, skew: float, kurt: float, n_trials: int, sr_std: float) -> float:
    """Probability the per-period Sharpe `sr` beats the best of `n_trials` zero-skill trials whose
    Sharpes have standard deviation `sr_std` (Bailey and Lopez de Prado). `kurt` is raw kurtosis."""
    g = 0.5772156649
    sr0 = sr_std * ((1 - g) * norm.ppf(1 - 1 / n_trials) + g * norm.ppf(1 - 1 / (n_trials * np.e)))
    denom = np.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr ** 2)
    return float(norm.cdf((sr - sr0) * np.sqrt(n_obs - 1) / denom))


def sharpe(r: pd.Series) -> float:
    r = r.dropna()
    return float(r.mean() / r.std() * np.sqrt(DAYS)) if len(r) > 2 and r.std() > 0 else float("nan")


def max_drawdown(r: pd.Series) -> float:
    eq = (1 + r.fillna(0)).cumprod()
    return float((eq / eq.cummax() - 1).min())


@dataclass
class Study:
    open: pd.DataFrame
    close: pd.DataFrame
    mkt_close: pd.Series
    vix_close: pd.Series
    eligible: pd.DataFrame      # bool, indexed by month-start (universe_build output, blocked months blanked)
    n_per_side: int = N_PER_SIDE
    mkt_open: pd.Series | None = None   # SPY open, needed only for the hedge

    def __post_init__(self):
        cal = self.close.index
        self.cal = cal
        ret = self.close.pct_change(fill_method=None)
        mret = self.mkt_close.pct_change()
        self.beta = rolling_beta(ret, mret)
        self.resid = residual_returns(ret, self.beta, mret)
        self.elig_daily = (self.eligible.reindex(cal, method="ffill")
                           .reindex(columns=self.close.columns).fillna(False).astype(bool))
        self.rank_lag = trailing_percentile_rank(self.vix_close.reindex(cal).ffill()).shift(1)
        self.oo = (self.open.shift(-1) / self.open - 1).fillna(0.0)  # open[d] to open[d+1]
        self._w: dict[int, pd.DataFrame] = {}

    def weights(self, n: int) -> pd.DataFrame:
        if n not in self._w:
            score = -cumulative_residual(self.resid, n)
            self._w[n] = signal_weights(score, self.beta, self.elig_daily, self.n_per_side)
        return self._w[n]

    def _core(self, n, h, x, s, cost_mult, g=None):
        wx = self.weights(n).mul(x, axis=0)
        if g is not None:
            wx = wx.mul(g, axis=0)
        wx = wx.fillna(0.0)
        book = book_from_signals(wx, h)
        gross = (book * self.oo).sum(axis=1)
        turn = wx.abs().sum(axis=1) / h * side_cost_bps(s.fillna(0.0), cost_mult) / 1e4
        cost = turn.shift(1).fillna(0.0) + turn.shift(1 + h).fillna(0.0)  # entry at t+1, exit at t+1+h
        short_n, long_n = book.clip(upper=0).abs().sum(axis=1), book.clip(lower=0).sum(axis=1)
        borrow = short_n * BORROW_PER_YEAR / DAYS
        haircut = (long_n * LONG_FAIL_P * LONG_LOSS + short_n * SHORT_ACQ_P * SHORT_POP) / DAYS
        return wx, book, gross, cost, borrow, haircut

    def _hedge(self, book: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        """SPY holding per day (workflow 10.3). Row d's book and beta are known at the close of d-1."""
        net = (book * self.beta).sum(axis=1).to_numpy()
        gross = book.abs().sum(axis=1).to_numpy()
        hold, prev = np.zeros(len(net)), 0.0
        for i in range(len(net)):
            hold[i] = -net[i] if abs(net[i] + prev) > HEDGE_BOUND * gross[i] else prev
            prev = hold[i]
        return pd.Series(hold, book.index), pd.Series(net, book.index)

    def run(self, n: int, h: int, lo: float = 0.5, hi: float = 0.9, conditioned: bool = True,
            cost_mult: float = 1.0, start: pd.Timestamp | None = None,
            end: pd.Timestamp = IS_END, oos: bool = False,
            vol_target: float | None = None, hedge: bool = False) -> dict:
        if end > IS_END and not oos:
            raise ValueError(f"window ends {end.date()}, past IS_END {IS_END.date()}; OOS is a one-shot")
        if hedge and self.mkt_open is None:
            raise ValueError("hedge needs mkt_open")
        s = exposure_scale(self.rank_lag, lo, hi)
        x = s if conditioned else pd.Series(1.0, index=self.cal).where(s.notna())
        g = None
        if vol_target is not None:
            _, _, g0, c0, b0, _ = self._core(n, h, x, s, cost_mult)
            sigma = (g0 - c0 - b0).rolling(VOL_WINDOW, min_periods=VOL_WINDOW).std().shift(1) * np.sqrt(DAYS)
            g = (vol_target / sigma).clip(upper=1.0).fillna(1.0)
        wx, book, gross, cost, borrow, haircut = self._core(n, h, x, s, cost_mult, g)
        net_beta = (book * self.beta).sum(axis=1)
        hedge_pnl = hedge_cost = 0.0
        if hedge:
            hold, net_beta_raw = self._hedge(book)
            spy_oo = (self.mkt_open.reindex(self.cal).shift(-1) / self.mkt_open.reindex(self.cal) - 1).fillna(0.0)
            hedge_pnl = hold * spy_oo
            hedge_cost = hold.diff().abs().fillna(hold.abs()) * HEDGE_COST_BPS / 1e4
            net_beta = net_beta_raw + hold
        gross_tot = gross + hedge_pnl

        last = self.cal[self.cal <= end]
        days = last[:-1]  # P&L on d uses open[d+1], which must be on or before `end`
        if start is not None:
            days = days[days >= start]
        days = days[s.reindex(days).notna().to_numpy()]
        net = (gross_tot - cost - borrow - hedge_cost).reindex(days)
        net_h = (gross_tot - cost - borrow - hedge_cost - haircut).reindex(days)
        entries = wx.reindex(days).iloc[:-h]  # signals whose exit falls inside the window
        gx = book.abs().sum(axis=1)
        return dict(
            n=n, h=h, days=days, rank_lag=self.rank_lag.reindex(days), scale=s.reindex(days),
            gross=gross_tot.reindex(days), cost=cost.reindex(days), net=net, net_haircut=net_h,
            sharpe=sharpe(net), sharpe_haircut=sharpe(net_h), max_dd=max_drawdown(net),
            round_trips=int((entries != 0).sum().sum()),
            active_days=int((s.reindex(days) > ACTIVE_SCALE).sum()),
            net_beta=net_beta.reindex(days), gross_exposure=gx.reindex(days),
            size_g=None if g is None else g.reindex(days),
        )

    def interaction(self, n: int, h: int, lags: int = 10, **kw) -> dict:
        """Unconditional (x=1) net daily return on the t-1 VIX percentile rank, one-sided."""
        base = self.run(n, h, conditioned=False, **kw)
        return newey_west_slope(base["net"], base["rank_lag"], lags)


def load_real() -> Study:
    """Build a Study from the IBKR daily pull and the universe build. Trailing
    returns, beta and residuals are computed (no forward return is touched) until `Study.run`."""
    from research.killed.stress_residual_reversal.universe_build import BARS, OUT, load_ibkr_panels

    close, _, _, spy = load_ibkr_panels()
    cal = close.index
    open_ = pd.DataFrame({
        s: pd.read_parquet(BARS / f"{s}.parquet").set_index("datetime").open.reindex(cal)
        for s in close.columns})
    # IBKR bars carry placeholder rows on no-trade days; load_ibkr_panels already masked close there.
    open_ = open_.where(close.notna())
    vix = pd.read_parquet(BARS / "VIX.parquet").set_index("datetime").close
    elig = pd.read_parquet(OUT / "universe_eligible.parquet")
    diag = pd.read_csv(OUT / "universe_diag.csv", parse_dates=["date"]).set_index("date")
    blocked = diag.index[diag.no_entries.to_numpy()].intersection(elig.index)
    elig.loc[blocked] = False  # rule 8: no new entries in months with too few names
    spy_open = pd.read_parquet(BARS / "SPY.parquet").set_index("datetime").open
    return Study(open_, close, spy, vix, elig, mkt_open=spy_open)
