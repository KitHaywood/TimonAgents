# CP1 — Terra Nova (Part 5 of 5)
### Sections 12–13: What Didn't Work & Pending Work

*Continued from cp1_part4.md*

---

## 12. What Didn't Work & Why

Negative results are as important as positive ones. These are the approaches that were
tested and rejected, with the reason why.

### 12.1 Mario / Pacman as standalone entry signals

**Tested:** Pure Pacman signal (mode='pacman'), pure Mario signal (mode='mario_entry'),
pure Kalman velocity signal (mode='kalman').

| Signal | Sharpe | Ann% | MDD% |
|---|---|---|---|
| Pure Pacman | 0.461 | 9.0% | -46.3% |
| Pure Kalman | 0.401 | 7.9% | -50.2% |
| Momentum (baseline) | 0.759 | 14.3% | -33.5% |

**Why they fail:** At daily frequency, the d1 and d2 signals are too noisy. The signal
fires, the position is entered at T close, and the next day's price move is essentially
random. The derivative signals capture the *shape* of recent price history but have no
predictive power for the *next* day's return. Momentum (12-1 month) works because it
captures a persistent behavioural anomaly (investor underreaction to earnings trends);
d1/d2 capture only the recent price curve shape.

**The fix:** Use d2 as exit timing (D2ReversalRM) rather than entry. This is the
architectural insight that makes the entire codebase work.

### 12.2 VolParity with normalise=False (the concentration bug)

**Tested:** VolParity with `target_vol_pct=1%/day`, `normalise=False`.

**Result:** Appeared to improve Sharpe (0.946) and Ann% (20.6%) but was a bug.
With typical stock vol of 1.5%/day, raw weight = 1%/1.5% = 67%, capped at 15%.
Only 6-7 positions fit in a 100% invested portfolio. The "improvement" was concentration
in 6 high-momentum names during a strong momentum environment — not a robust strategy.

**Why it's a bug, not a feature:** In a bear market (2008, 2022), 6 concentrated momentum
names all crash together. The MDD was already -35.6% with the bug — worse than EqualWeight.
In a stress scenario, it would be catastrophic.

### 12.3 RegimeFilter with force_exit=True

**Tested:** RegimeFilterRM with `force_exit=True` — exit all positions when regime turns bad.

| Config | Sharpe | Ann% | MDD% |
|---|---|---|---|
| force_exit=False | 0.792 | 11.6% | -26.0% |
| **force_exit=True** | **0.207** | **1.3%** | **-21.0%** |

**Why it fails:** The SPY 200d MA triggers during the early stages of a bear market —
often 10-20% into the drawdown, not at the top. Forcing exits at this point locks in
losses. The regime then stays "bad" during the recovery (SPY remains below 200d MA for
months), blocking re-entry. The portfolio sits in cash while the market rallies 50-100%.

The correct behaviour is to block *new* capital deployment in bad regimes while letting
*existing* positions run to their natural exit. This is what `force_exit=False` does.

### 12.4 Active universe pre-filter (63d/126d window)

**Tested:** `active_universe_window=63` and `active_universe_window=126` — pre-filter the
eligible universe to the top-30 tickers by 63-day composite score before running the main
252-day momentum signal.

**Result:** Both settings hurt annual return vs `active_universe_window=0` (disabled).

**Why it fails:** The 63-day pre-filter introduces churn that is inconsistent with the
252-day signal lookback. A ticker that ranks highly on 252-day momentum may temporarily
rank poorly on 63-day momentum (short-term dip within a long-term trend). The pre-filter
exits these positions prematurely, then re-enters them later — paying commission twice for
no benefit.

**The deeper issue:** The 63-day score is essentially a shorter-horizon momentum signal.
Adding it as a pre-filter is equivalent to adding a second, noisier momentum signal that
overrides the primary signal. The primary signal (252d) is better.

### 12.5 Flat stop-loss as primary exit

**Tested:** FlatRM with `stop_loss=-15%` as the primary exit mechanism.

**Why it fails:** A flat stop fires on early volatility before the position has had time
to develop. A stock that enters at $100, dips to $85 (-15%), and then rallies to $130
would be stopped out at $85 — missing the entire rally. The trailing stop avoids this by
only firing after the position has *first risen* and *then fallen back*.

Flat stops are appropriate for very short-term strategies where the entry thesis is
invalidated by any adverse move. For a monthly-rebalance momentum strategy with a 42-day
average hold, flat stops are too blunt.

### 12.6 Weekly rebalance

**Tested:** `rebalance_freq='weekly'` — rebalance every Monday instead of first trading
day of month.

**Result:** Higher commission drag, lower Sharpe. The momentum signal (252-day lookback)
does not change meaningfully week-to-week. Weekly rebalance generates ~4× the trades for
minimal signal improvement.

### 12.7 Kalman filter as entry signal

**Tested:** `mode='kalman'` — use Kalman filter velocity as the primary entry signal.

**Result:** Sharpe 0.401, Ann% 7.9%, MDD -50.2% — significantly worse than momentum.

**Why it fails:** The Kalman filter velocity is a short-term signal (tracks recent price
velocity). It has the same problem as d1/d2: it captures recent price shape but has no
predictive power for future returns at the 1-3 month horizon where momentum has its edge.

---

## 13. Pending Work

### 13.1 Walk-forward validation

**Status:** Not yet run.

**What it is:** Rolling 3-year in-sample / 1-year out-of-sample windows, stepped forward
by 1 year. This tests whether the strategy parameters are stable across time — i.e., that
the same parameters that work in 2006-2009 also work in 2010-2013, 2014-2017, etc.

**Why it matters:** The current IS/OOS split (2006-2015 / 2016-2024) is a single split.
Walk-forward validation provides 13 independent OOS windows, giving much stronger evidence
against overfitting.

**Implementation:** `sweep.py` can be adapted to run walk-forward by iterating over
`(start_date, end_date)` pairs. The parameter set is fixed (Config Y) — this is a
validation run, not a new parameter search.

### 13.2 Defensive ETF rotation signal

**Status:** Not yet implemented.

**What it is:** A dedicated signal for the defensive ETF sleeve (TLT, IEF, GLD, etc.)
that uses a different signal logic than equity momentum. For example, a yield-curve-based
signal for bond ETFs, or a macro regime signal for gold.

**Why it matters:** Currently, defensive ETFs compete for slots in the top-20 using the
same 252-day momentum signal as equities. This works (TLT and GLD often rank highly in
bear markets) but is not optimal — bond ETF momentum has different characteristics than
equity momentum.

**Proposed approach:** Separate the universe into equity and defensive sleeves. Run the
equity momentum signal on equities and a dedicated bond/commodity signal on defensives.
Allocate a fixed fraction of NAV (e.g. 20%) to the defensive sleeve.

### 13.3 Live paper trading validation

**Status:** Not yet started.

**What it is:** Run Config Y in paper trading mode (simulated trades with real-time prices)
for 3-6 months to validate that the backtest fill assumptions (T-close entry, T+1 open RM
stops) are achievable in practice.

**Key questions to answer:**
- Can we consistently fill at the closing auction price?
- What is the actual slippage on RM stop exits at T+1 open?
- Does the monthly rebalance signal fire on the correct dates?

### 13.4 Transaction cost model refinement

**Status:** Using flat 25 bps/side.

**What it is:** Replace the flat commission model with a more realistic model that
accounts for market impact (position size relative to ADV), bid-ask spread, and
borrowing costs for short positions.

**Why it matters:** At $1M NAV, 25 bps is a reasonable approximation. At $10M+ NAV,
market impact becomes significant for small-cap names in the top-50.

### 13.5 Regime-conditional parameter adaptation

**Status:** Idea stage.

**What it is:** Use different trail stop levels in different regimes. For example:
- Good regime: trail = -8% (Config Y)
- Degraded regime: trail = -6% (tighter, more protective)
- Bad regime: no new entries (existing positions use -6% trail)

**Why it might help:** In degraded regimes, momentum tends to be less reliable and
reversals are faster. A tighter trail in degraded regimes would reduce MDD further
without hurting Ann% in good regimes.

---

## Appendix: File Map

| File | Role |
|---|---|
| `universe.py` | Point-in-time universe construction |
| `indicators.py` | SG d0/d1/d2, Kalman, ER, Hurst, OBV, ATR |
| `signals.py` | SignalEngine: momentum, Pacman, Mario, composite |
| `allocator.py` | EqualWeight, ConvictionWeight, VolParity, SalamiV2, FractionalKelly |
| `rm_policy.py` | NoRM, FlatRM, ATRScaledRM, D2ReversalRM, RegimeFilterRM, CompositeRM |
| `engine.py` | BacktestEngine: strict accounting, fill timing, MTM, commission |
| `sweep.py` | Parameter sweep harness |
| `run_best.py` | Focused run script for best configs |
| `run_regime.py` | Regime analysis run script |
| `validate_accounting.py` | Accounting validation tool |
| `diagnose_dd.py` | Drawdown diagnosis tool |
| `fetch_data.py` | Polygon OHLCV data fetch (102 tickers) |
| `FINDINGS.md` | Full documented results, all 10 generations |
| `PLAN.md` | Current research plan |
| `md_checkpoints/cp1_part1.md` | This document (sections 1-4) |
| `md_checkpoints/cp1_part2.md` | This document (sections 5-6) |
| `md_checkpoints/cp1_part3.md` | This document (sections 7-8) |
| `md_checkpoints/cp1_part4.md` | This document (sections 9-11) |
| `md_checkpoints/cp1_part5.md` | This document (sections 12-13 + appendix) |

---

*End of CP1 — Terra Nova*
*Next checkpoint will be created when the next major research phase is complete.*
*Link back: this is the origin document — no prior checkpoint exists.*
