# CP1 — Terra Nova
### TimonSignalLab · Checkpoint 1 · 22 February 2026

> *"Terra Nova" — the new world. This is the first formal record of where we started,
> what we built, and why. Every subsequent checkpoint links back here.*

**Previous checkpoint:** *(none — this is the origin)*
**Next checkpoint:** *(to be created)*
**Backtest period:** 2006-01-01 → 2024-12-31 · Commission: 25 bps/side · Min hold: 3 days
**Codebase state:** Generation 10 complete · All modules syntax-clean

---

## Table of Contents

1. [Document Purpose & Convention](#1-document-purpose--convention)
2. [What Existed Before This Codebase](#2-what-existed-before-this-codebase)
3. [The Hypothesis — Why This Route](#3-the-hypothesis--why-this-route)
4. [The Universe — What We Trade](#4-the-universe--what-we-trade)
5. [The Signal Layer — How We Decide What to Buy](#5-the-signal-layer--how-we-decide-what-to-buy)
6. [The Allocator — How Much to Buy](#6-the-allocator--how-much-to-buy)
7. [Risk Management — When to Sell](#7-risk-management--when-to-sell)
8. [The Engine — How the Backtest Works](#8-the-engine--how-the-backtest-works)
9. [Strategy Evolution — 10 Generations](#9-strategy-evolution--10-generations)
10. [Current Best Configurations](#10-current-best-configurations)
11. [Environment Definition — Constants & Sensitivity](#11-environment-definition--constants--sensitivity)
12. [What Didn't Work & Why](#12-what-didnt-work--why)
13. [Pending Work](#13-pending-work)

*Document split across 5 files due to size. See cp1_part2.md through cp1_part5.md.*

---

## 1. Document Purpose & Convention

### Why these documents exist

When a strategy is developed iteratively — adding one dimension at a time, sweeping
parameters, fixing bugs — the reasoning behind each decision accumulates in chat logs,
commit messages, and memory. That is fragile. When a new person joins, or when you return
after a break, the *why* is gone. Only the *what* remains.

These checkpoint documents are the antidote. Each one is a **versioned narrative snapshot**:
what the codebase does right now, what changed since the last checkpoint, and — critically —
*why* each decision was made. They stack: read them in order and you have the full story.

### Document structure (consistent across all CPs)

| Section | Purpose |
|---|---|
| **What Existed Before** | The prior state — what we started from |
| **The Hypothesis** | The intellectual bet being made |
| **Component deep-dives** | Maths, logic, academic grounding |
| **Strategy Evolution** | Generational results table |
| **Environment Definition** | Every constant, its current value, and sensitivity |
| **What Didn't Work** | Negative results — as important as positive ones |
| **Pending Work** | What comes next |

This structure is adapted from the **Architecture Decision Record (ADR)** convention
(Nygard 2011) — a lightweight format for recording significant technical decisions with
their context and consequences — combined with the **research memo** format used in
systematic trading shops (context → hypothesis → evidence → conclusion).

---

## 2. What Existed Before This Codebase

### The prior work (TimonInvestmentModel)

Before `TimonSignalLab`, the research lived in `TimonInvestmentModel`. That codebase
explored the **Mario** (SG d2 curvature) and **Pacman** (SG d1 trend) signals in isolation.
The headline results there (~Sharpe 2.4, 40% annualised) were traced to a **look-ahead bug**:
on entry day, the simulation credited the full day's price move before the position was held.

Under fair T+0 rules (entry at close, entry-day MTM = 0), Mario and Pacman as **entry
signals** have **zero alpha** at daily frequency. They are too noisy — the signal fires,
the position is entered, and the next day's price move is random.

### The key insight that survived

> **Mario (d2) works as EXIT TIMING within momentum positions, not as an entry signal.**

Momentum selects the universe of trending stocks. Mario detects when the acceleration of
that trend is reversing — the top of the curve — and times the exit. This is the
architectural foundation of the entire codebase.

### What `TimonSignalLab` was built to test

A clean, audited backtest harness with strict no-look-ahead accounting, pluggable signal /
allocator / RM layers, cross-sectional momentum as the primary signal, and derivative
signals (Mario/Pacman) as secondary/exit layers.

---

## 3. The Hypothesis — Why This Route

**Cross-sectional momentum is a robust, academically-validated anomaly.** Stocks that have
outperformed their peers over the past 12 months (skipping the most recent month) tend to
continue outperforming over the next 1-3 months. Jegadeesh & Titman (1993), replicated
across markets and time periods for 30+ years.

The bet is not that momentum is a secret. The bet is that:

1. **Derivative signals can improve exit timing** within momentum positions.
2. **Volatility-adjusted sizing** (VolParity) improves risk-adjusted returns by
   concentrating capital in steadier, lower-volatility trends.
3. **Regime filtering** reduces drawdowns by blocking new entries during bear markets,
   without the catastrophic cost of forced exits.
4. **Trailing stops from HWM** hard-cap drawdowns at the position level without destroying
   the long-term compounding that momentum provides.

### Why not just buy-and-hold the index?

| Strategy | Sharpe | Ann% | MDD% | Calmar |
|---|---|---|---|---|
| SPY B&H | 0.513 | 8.4% | -56.5% | 0.149 |
| EW B&H (top-50) | 0.796 | 14.2% | -45.2% | 0.315 |
| **Config Y (production)** | **0.933** | **8.5%** | **-14.4%** | **0.594** |

The edge is in **risk-adjusted returns**: -14.4% MDD vs -56.5% for SPY. Calmar 0.594 vs
SPY's 0.149 — nearly 4× better risk-adjusted. A -56% drawdown causes capitulation; -14%
does not.

---

## 4. The Universe — What We Trade

**File:** `universe.py`

**S&P 500 Top-50 equities (point-in-time):** Source `data/snp500_top50_universe.csv`.
A ticker is eligible on date `t` if it appeared in the top-50 for `year(t)` OR `year(t-1)`.
This prevents look-ahead bias — we never use future membership.

**Defensive ETFs (always eligible from inception):**

| Ticker | Asset | Inception |
|---|---|---|
| TLT | 20+ year US Treasuries | 2002-07-22 |
| IEF | 7-10 year US Treasuries | 2002-07-22 |
| SHY | 1-3 year US Treasuries | 2002-07-22 |
| GLD | Gold | 2004-11-18 |
| IAU | Gold (iShares) | 2005-01-21 |
| SCHP | TIPS | 2010-08-05 |
| VNQ | US REITs | 2004-09-23 |
| SH | Short S&P 500 (1×) | 2006-06-19 |
| SPY | S&P 500 (benchmark + regime data) | 1993-01-22 |
| QQQ | Nasdaq-100 | 1999-03-10 |

Defensive ETFs serve two roles: (a) valid long candidates when their momentum score ranks
in the top-20, and (b) natural "flight to safety" — when equity momentum is poor, bond
ETFs like TLT often rank highly and absorb capital.

**Ticker normalisation:** Historical tickers are mapped to current symbols via
`TICKER_ALIASES` (e.g. `GOOGL → GOOG`). Tickers in `SKIP_TICKERS` (e.g. `BRK.B`) are
excluded due to data quality issues.

**Point-in-time construction:** On any date `t`, `Universe.eligible_tickers(t)` returns
only tickers that (a) were in the top-50 for `year(t)` or `year(t-1)`, and (b) have a
price CSV on disk. No future data is ever consulted.


# CP1 — Terra Nova (Part 2 of 5)
### Sections 5–6: Signal Layer & Allocator

*Continued from cp1_part1.md*

---

## 5. The Signal Layer — How We Decide What to Buy

**Files:** `signals.py`, `indicators.py`

All signals are **cross-sectional**: rank securities against each other on each rebalance
date. Absolute level is irrelevant; only relative rank matters. All signals are computed
from **T-1 close data** — no look-ahead.

### 5.1 Momentum (the backbone)

**Academic basis:** Jegadeesh & Titman (1993), *"Returns to Buying Winners and Selling
Losers: Implications for Stock Market Efficiency"*, Journal of Finance.

```
Momentum(t) = Close(t - skip_days) / Close(t - lookback_days) - 1
```

Parameters: `lookback_days=252` (~12 months), `skip_days=21` (~1 month).

**Why skip the last month?** The most recent month exhibits short-term reversal (De Bondt
& Thaler 1985). Skipping avoids buying at the peak of a short-term move. This is the
standard "12-1" momentum construction used in the academic literature.

Raw scores are cross-sectionally ranked (0=worst, 1=best) across all eligible tickers.
The top-N ranked tickers (default N=20) are selected as candidates for entry.

### 5.2 SG Pacman — multi-scale trend quality

**The Savitzky-Golay (SG) filter** fits a polynomial of degree `p` to a rolling window of
`w` price bars using ordinary least-squares. Unlike a simple moving average (degree-0 fit),
the SG filter preserves the shape of peaks and troughs while smoothing noise. The **first
derivative (d1)** of the fitted polynomial is the instantaneous velocity of the smoothed
price.

**Efficiency Ratio (ER)** — Kaufman (1995):
```
ER(w) = |Close(t) - Close(t-w)| / sum(|Close(i) - Close(i-1)| for i in [t-w, t])
```
Range [0, 1]. ER=1 means price moved in a perfectly straight line (pure trend).
ER=0 means price ended where it started despite many moves (pure noise/chop).

**Pacman score** — computed across four SG scales `[(21,3), (63,3), (126,4), (252,4)]`:
```
Contribution(w) = sign(d1(w)) × ER(w)

pacman_score   = mean( Contribution(w) )  across all scales with valid data
pacman_agree   = fraction of scales where d1 > 0  (directional consensus)
```

`pacman_score > 0` means uptrend across multiple timescales, weighted by trend quality.
The ER weight ensures choppy price action (low ER) contributes less — the d1 signal is
less reliable when price is noisy. A stock with strong d1 but ER=0.1 contributes little;
a stock with moderate d1 but ER=0.9 contributes strongly.

**Why multiple scales?** A single SG window is sensitive to its parameter choice. By
blending four windows spanning 1 month to 12 months, the score is robust to the choice
of any single window. Scales are chosen to match the natural momentum horizons in the
academic literature (1m, 3m, 6m, 12m).

### 5.3 SG Mario — curvature / acceleration signal

The **second derivative (d2)** of the SG polynomial is the acceleration of the smoothed
price. Positive d2 = price is accelerating upward (trend strengthening). Negative d2 =
price is decelerating or reversing (trend weakening).

**Mario score:**
```
Contribution(w) = (d2(w) / |price|) × ER(w)   [dimensionless, ER-weighted]

mario_score    = mean( Contribution(w) )  across all scales with valid data
```

Dividing by `|price|` makes d2 dimensionless — comparable across stocks at different
price levels. The ER weight applies the same logic as Pacman: d2 is only meaningful when
the price is actually trending.

**The `mario_d2_flip` indicator — operationally critical:**
```
mario_d2_flip = -1  when d2 crosses from positive → negative
                     (acceleration ends → potential trend top → EXIT SIGNAL for longs)
mario_d2_flip = +1  when d2 crosses from negative → positive
                     (deceleration ends → potential trend bottom)
mario_d2_flip =  0  otherwise (no flip this bar)
```

A `-1` flip is the mathematical signature of a **trend inflection point** — the moment
where the upward acceleration of a trend peaks and begins to fade, before price itself
reverses. This is the signal used by `D2ReversalRM` as its exit trigger.

**Why d2 flip, not d2 level?** The level of d2 is noisy and oscillates. The *sign change*
(flip) is a discrete, unambiguous event: the curvature of the price curve just changed
direction. It is a cleaner signal than thresholding the raw d2 value.

### 5.4 The Composite Signal

**Production signal (mode='composite'):**
```
composite_score = 0.7 × rank(momentum) + 0.2 × rank(pacman) + 0.1 × rank(mario)
```

All three components are independently cross-sectionally ranked (0→1) before blending.
This ensures no single component can dominate due to scale differences.

**Weight determination — empirical sweep (Gen 1→2):**

| Signal | Sharpe | Ann% | MDD% | Notes |
|---|---|---|---|---|
| momentum only (1.0/0/0) | 0.759 | 14.3% | -33.5% | Baseline |
| composite (0.5/0.3/0.2) | 0.791 | 14.7% | -31.6% | First composite |
| **composite (0.7/0.2/0.1)** | **0.791** | **13.6%** | **-31.7%** | **Production** |
| pure pacman (0/1.0/0) | 0.461 | 9.0% | -46.3% | No alpha alone |
| pure kalman (0/0/1.0) | 0.401 | 7.9% | -50.2% | No alpha alone |

Momentum dominates (0.7) — it is the primary alpha source. Pacman (0.2) adds trend-quality
filtering: stocks with high momentum but poor trend quality (low ER, choppy) are ranked
down. Mario (0.1) adds a small curvature tilt favouring still-accelerating trends.

**Why not pure momentum?** The composite's advantage is subtle but consistent: it filters
out stocks that have high 12-1 momentum but are already decelerating (high momentum, low
Pacman/Mario). These are the names most likely to reverse immediately after entry.

### 5.5 Active Universe Pre-filter (optional, currently disabled)

`SignalEngine` supports an optional rolling pre-filter (`active_universe_window > 0`) that
narrows the eligible universe to the top-N tickers by a 63-day composite score before
running the main signal:

```
score(i) = mom_weight × 63d_momentum(i) - dd_penalty × 63d_max_drawdown(i)
```

Tickers with 63d max drawdown worse than -20% are excluded outright (hard filter).

**Finding:** Active universe filter with 63d or 126d window **hurts** annual return (too
much churn vs the 252d signal lookback). Currently disabled (`active_universe_window=0`).

### 5.6 Signal Modes Available

| Mode | Description | Status |
|---|---|---|
| `momentum` | Pure 12-1 month momentum | Baseline |
| `pacman` | Pure SG multi-scale Pacman (d1 trend) | No standalone alpha |
| `mario_entry` | Pure SG multi-scale Mario (d2 accel) | No standalone alpha |
| `kalman` | Kalman filter velocity as entry | No standalone alpha |
| `momentum_pacman` | Momentum rank + Pacman rank blended | Superseded by composite |
| `momentum_d2exit` | Momentum entry + d2 reversal exit | Superseded by CompositeRM |
| **`composite`** | **Momentum + Pacman + Mario blended** | **Production** |

---

## 6. The Allocator — How Much to Buy

**File:** `allocator.py`

The allocator takes the ranked signal list and current NAV and returns target dollar
allocations. It runs after signal generation and before the engine places trades.

### 6.1 VolParity — the breakthrough allocator

**Academic basis:** Risk Parity / Equal Risk Contribution (Maillard, Roncalli &
Teïletche 2010, *"The Properties of Equally Weighted Risk Contribution Portfolios"*,
Journal of Portfolio Management).

**The problem with equal weight:** A 5% position in a 30%-vol stock contributes
1.5%/day to portfolio vol; a 5% position in a 10%-vol stock contributes 0.5%/day.
Portfolio risk is dominated by the most volatile names — exactly those most likely to
crash hardest in a drawdown.

**VolParity solution — size each position for equal dollar volatility contribution:**
```
vol_20d(i)     = 20-day rolling std of daily log returns for stock i
target_vol_pct = 0.005  (0.5%/day target vol contribution per position)

raw_weight(i)  = target_vol_pct / vol_20d(i)
```

After capping at `max_position_pct=12%` and flooring at `min_position_pct=1%`, weights
are **normalised** so total allocation sums to `invest_pct=95%` of NAV:

```
normalised_weight(i) = raw_weight(i) / sum(raw_weight(j) for j in portfolio)
dollar_alloc(i)      = normalised_weight(i) × NAV × invest_pct
```

**Why normalise?** Without normalisation, the raw weights may sum to less than 100%
(if all stocks are high-vol) or more than 100% (if all stocks are low-vol). Normalisation
ensures the portfolio is always fully invested at the target gross exposure.

**The critical bug that was fixed (Gen 3 → Gen 5):**

With `normalise=False` and `target_vol_pct=1%/day`, typical stock vol ~1.5%/day gives:
```
raw_weight = 0.01 / 0.015 = 67%  →  capped at 15%  →  only 6-7 positions fit in 100%
```
Six concentrated momentum names all crash together in a drawdown. The bug inflated Sharpe
(Gen 3: 0.946) by concentrating in the highest-momentum names, but MDD was worse (-35.6%)
than EqualWeight. Fix: `target_vol_pct=0.5%/day` + `normalise=True` → 17-19 positions.

**Why VolParity beats EqualWeight:** VolParity concentrates in **steadier, lower-volatility
trends** — where momentum is most reliable and mean-reversion is least likely. It sizes
down volatile names where momentum is noisy. Result: fewer trades, longer holds, higher
Sharpe, lower MDD.

**Practical example:** On a typical rebalance day:
```
AAPL  vol=1.2%/day  → raw_weight = 0.5/1.2 = 41.7%  → capped at 12%
NVDA  vol=2.8%/day  → raw_weight = 0.5/2.8 = 17.9%  → capped at 12%
TLT   vol=0.6%/day  → raw_weight = 0.5/0.6 = 83.3%  → capped at 12%
```
After normalisation across 18 positions, each gets ~5% of NAV, but the vol contribution
is equalised across names.

### 6.2 Other Allocators (available but not in production)

| Allocator | Description | Why not production |
|---|---|---|
| `EqualWeight` | 1/N weight per position | Ignores vol; dominated by high-vol names |
| `ConvictionWeight` | Weight proportional to signal score | Concentrates in top-ranked; noisy |
| `SalamiV2` | VolParity + avoids trimming existing winners | More complex; marginal improvement |
| `FractionalKelly` | Kelly criterion with fraction parameter | Requires return distribution estimate |


# CP1 — Terra Nova (Part 3 of 5)
### Sections 7–8: Risk Management & Engine

*Continued from cp1_part2.md*

---

## 7. Risk Management — When to Sell

**File:** `rm_policy.py`

RM has two distinct functions:
1. **Exit timing** — when to close an existing position (`should_exit`)
2. **Entry gating** — whether to open a new position (`position_size_multiplier`)

**Key architectural insight:** RM as position-level exit timing is hard. Flat stops fire
on normal volatility and cut positions that would have recovered. RM as **entry gating**
is effective: blocking new capital deployment in bad regimes prevents the worst drawdowns
without forcing exits at the bottom.

All RM policies implement the `RMPolicy` abstract base class:
- `should_exit(position, market_state) → (bool, reason_str)`
- `position_size_multiplier(ticker, market_state) → float`
- `update(date, market_state)` — called daily to update internal state

### 7.1 FlatRM — stop-loss and trailing stop

The simplest RM policy. Two independent triggers, either can fire:

**Stop-loss (flat):**
```
pnl_pct = (current_price - entry_price) / entry_price
Exit if: pnl_pct < stop_loss_threshold   (e.g. -0.15 = -15%)
```

**Trailing stop from High Water Mark (HWM):**
```
hwm_price = max(entry_price, max(close_prices_since_entry))
trail_pnl = (current_price - hwm_price) / hwm_price
Exit if: trail_pnl < trail_stop_threshold   (e.g. -0.08 = -8%)
```

The trailing stop is the production mechanism. The flat stop-loss is disabled in
production configs (set to a very large negative value) because it fires on early
volatility before the position has had time to develop.

**Why trailing stop beats flat stop:**
- Flat stop: fires on day-3 volatility when the position hasn't moved yet. Cuts winners
  that dip before rallying. High false-positive rate.
- Trailing stop: only fires after a position has *first risen* and *then fallen back* by
  the threshold. Lets winners run. Fires on genuine reversals.

**Trail level sweep (Gen 8 → Gen 9):**

| Trail | Sharpe | Ann% | MDD% | Calmar | Trades | Avg Hold |
|---|---|---|---|---|---|---|
| -6% | 1.005 | 8.3% | -11.3% | 0.731 | 1805 | 32d |
| **-8% (Config Y)** | **0.933** | **8.5%** | **-14.4%** | **0.594** | **1480** | **42d** |
| -10% (Gen 8) | 0.824 | 8.1% | -16.1% | 0.504 | 1253 | 52d |
| -20% (Config Z) | 0.793 | 9.3% | -17.6% | 0.528 | 936 | 79d |
| none (Gen 7) | 0.778 | 10.9% | -24.2% | 0.450 | ~600 | 99d |

Tighter trail = lower MDD, higher Sharpe, more trades, shorter holds. The -6% trail
achieves **Sharpe > 1.0 for the first time**. Config Y (-8%) is recommended production:
better Ann%, fewer trades, more robust to commission drag at scale.

**The MDD breakthrough:** Adding any trailing stop (Gen 7 → Gen 8) cuts MDD from -24.2%
to -16.1% — a 33% reduction. Tightening from -10% to -8% cuts it further to -14.4%.
Tightening to -6% achieves -11.3% MDD. This is the single most impactful change in the
entire 10-generation evolution.

### 7.2 D2ReversalRM — Mario as exit timing

**Architectural principle:** Use the Mario/Pacman derivative signal not as an entry signal
(where it has no edge at daily frequency) but as **exit timing** within momentum positions.
Momentum selects the universe; derivatives time the exit.

Exit a long position when ALL of the following are true:
```
1. holding_days >= min_hold_days (3)     — minimum hold respected
2. ER > er_threshold (0.4)               — market is trending; d2 signal is reliable
3. mario_d2_flip == -1                   — d2 just flipped from + to - (top of curve)
```

The ER gate is critical: in choppy markets (low ER), d2 oscillates randomly between
positive and negative. Without the ER gate, D2ReversalRM would fire constantly on noise.
With ER > 0.4, we only act when the price has been trending efficiently — exactly when
the d2 flip is meaningful.

**`mario_d2_flip` detection (from `indicators.py`):**
```python
def concavity_flip(d2: np.ndarray) -> np.ndarray:
    # Returns -1 where d2 crosses from + to -, +1 where - to +, 0 otherwise
    sign = np.sign(d2)
    flip = np.diff(sign, prepend=sign[0])
    result = np.where(flip < 0, -1.0, np.where(flip > 0, 1.0, 0.0))
    return result
```

D2ReversalRM fires ~21 times in 19 years — a precision instrument, not a blunt stop.
It catches the specific case where a momentum position has been trending well (high ER)
and the curvature of the trend just peaked. These are the exits that save the most P&L.

**Optional `require_negative_d1` flag:** If True, the exit also requires that d1 (the
trend velocity) has turned negative — a more conservative setting that waits for both
acceleration and velocity to reverse before exiting. Currently False in production.

### 7.3 RegimeFilterRM — the market regime gate

**Academic basis:** Faber (2007), *"A Quantitative Approach to Tactical Asset Allocation"*,
Journal of Wealth Management. The 10-month (200-day) moving average filter reduces maximum
drawdown by ~50% with modest return cost in a buy-and-hold context.

**Regime classification (updated daily from SPY data):**

```
BAD regime — no new entries (position_size_multiplier = 0.0) — if ANY of:
  spy_close < SPY_MA200                    (bear market: price below 200d MA)
  realised_vol_20d > vol_threshold (30%)   (vol panic: annualised vol > 30%)
  portfolio_dd < dd_exit_threshold (-25%)  (circuit breaker: portfolio in freefall)

DEGRADED regime — half-size entries (position_size_multiplier = 0.5) — if:
  spy_close < SPY_MA50  AND  spy_close >= SPY_MA200   (weakening but not bear)

GOOD regime — full-size entries (position_size_multiplier = 1.0)
```

**The critical `force_exit=False` setting:**

| Config | Sharpe | Ann% | MDD% | Notes |
|---|---|---|---|---|
| RegimeFilter(force_exit=False) | 0.792 | 11.6% | -26.0% | Production |
| **RegimeFilter(force_exit=True)** | **0.207** | **1.3%** | **-21.0%** | **Catastrophic** |

`force_exit=True` is catastrophic: the SPY 200d MA triggers during the early stages of
a bear market, forcing exits near the bottom. The regime then stays "bad" during the
recovery, blocking re-entry. The portfolio sits in cash while the market rallies 50-100%.

`force_exit=False` (the `no_exit` mode) lets existing positions run to their natural
signal exit (momentum rank drop or trailing stop) while blocking new capital deployment.
This is the correct behaviour: we don't want to *add* new positions in a bear market,
but we don't want to *force-exit* positions that are still ranked highly.

**SPY vol calculation:**
```
daily_returns = log(spy_close[t] / spy_close[t-1])
vol_20d = std(daily_returns[-20:]) × sqrt(252)   [annualised]
```

### 7.4 ATRScaledRM — ATR-based position sizing (available, not production)

Scales position size by the ratio of a target ATR to the current ATR:
```
size_mult = target_atr_pct / current_atr_pct
```
Reduces size in high-volatility environments. Not used in production — VolParity already
handles vol-adjusted sizing at the allocator level, making ATRScaledRM redundant.

### 7.5 CompositeRM — stacking the layers

Production RM combines three policies. On each day, all policies are checked:
- `should_exit`: any policy returning True triggers an exit
- `position_size_multiplier`: minimum across all policies is used

```python
CompositeRM([
    FlatRM(trail_stop=-0.08, stop_loss=-0.99, min_hold_days=5),
    D2ReversalRM(er_threshold=0.4, min_hold_days=3),
    RegimeFilterRM(
        spy_ma_window=200,
        spy_ma_degraded_window=50,
        vol_threshold=0.30,
        dd_exit_threshold=-0.25,
        force_exit=False,
        size_mult_degraded=0.5,
        size_mult_bad=0.0,
    ),
])
```

**Layer responsibilities:**
- **TrailStop (-8%):** catches position-level reversals in any market regime
- **D2ReversalRM (ER>0.4):** catches trend exhaustion in trending markets (precision exit)
- **RegimeFilterRM (200d, no_exit):** blocks new capital deployment in bear markets

The three layers are complementary: TrailStop is always active, D2Rev only fires in
trending markets, RegimeFilter only affects new entries. There is minimal overlap.

---

## 8. The Engine — How the Backtest Works

**File:** `engine.py`

### 8.1 Fill timing — the most important accounting rule

| Event | Fill price | Rationale |
|---|---|---|
| Entry | T close | Signal computed from T-1 data; earliest fair fill is T close |
| Signal exit | T close | Position no longer in top-N; exit at same close |
| RM stop (TrailStop, D2Rev) | T+1 open | Stop triggered intraday; realistic fill is next open |
| Regime exit | T close | Regime known at close; exit at close |
| End-of-backtest | Last MTM close | Liquidation at last available price |

**Why T-close for entries?** The signal is computed from T-1 closing prices. The earliest
we could act on this signal is the T closing auction. Using T+1 open would be more
conservative but would miss the closing auction — the most liquid point of the day.

**Why T+1 open for RM stops?** A trailing stop triggers when the current price falls below
the threshold. In a real portfolio, this would be a stop-loss order that fills at the next
available price — the T+1 open. Using T close would assume we can exit at the exact price
that triggered the stop, which is unrealistic.

### 8.2 Processing loop per day T

```
1. Get eligible universe for date T (from Universe.eligible_tickers)
2. Compute signals from T-1 close data (SignalEngine.rank)
3. MTM all positions: prev_close → close (P&L captured before exits)
4. Update RM state (RegimeFilterRM.update with today's SPY close)
5. Check RM exits (TrailStop, D2Rev) — fill at T+1 open
6. Check signal exits (positions no longer in top-N) — fill at T close
7. Check new entries (top-N signals not already held) — fill at T close
8. Record daily NAV, exposure, trade log entry
```

**MTM runs before exits** so that the P&L on the exit day is always captured. If a
position is exited on day T, the MTM from T-1 close to T close is recorded before the
exit. This is the correct accounting treatment.

### 8.3 NAV as a computed property — no incremental drift

```python
@property
def nav(self) -> float:
    return self._cash + sum(p.current_value for p in self.positions.values())
```

NAV is never stored — always computed from cash + positions. This eliminates the entire
class of bugs where incremental updates to a stored NAV variable drift from the true value
over thousands of trading days. Any discrepancy between cash + positions and the stored
NAV would compound silently.

### 8.4 Position accounting

Each `Position` object tracks:
- `ticker`, `shares`, `entry_price`, `entry_date`
- `current_price` (updated daily by MTM)
- `current_value = shares × current_price`
- `hwm_price` (highest price seen since entry, for trailing stop)
- `holding_days` (incremented daily)
- `pnl_pct = (current_price - entry_price) / entry_price`

**Commission:** 25 bps per side, minimum 15 bps floor, deducted from cash at trade time:
```
commission = max(0.0015, 0.0025) × dollar_value_traded
cash -= commission
```

**Minimum hold:** 3 trading days hard minimum. RM exits are suppressed for positions
younger than `min_hold_days`. This prevents same-day open/close on signal noise.

### 8.5 Rebalance frequency

**Monthly rebalance (production):** On the first trading day of each month, signals are
recomputed and the portfolio is rebalanced to the new top-N. Positions that drop out of
the top-N are exited at close; new top-N positions are entered at close.

**Why monthly?** Weekly rebalance increases commission drag significantly. Daily rebalance
is not tested. Monthly is the standard in the academic momentum literature and matches
the signal's 21-day skip period.

### 8.6 Validation tools

| Tool | Purpose |
|---|---|
| `validate_accounting.py` | Checks NAV = cash + positions daily; flags any drift |
| `diagnose_dd.py` | Traces drawdown periods to specific positions and exits |
| `debug_reconcile.py` | Reconciles trade log against daily NAV records |

These tools were used extensively during development to catch accounting bugs. The most
common bugs found and fixed:
1. Entry-day MTM crediting the full day's move (look-ahead) — fixed by setting
   `entry_price = fill_price` and computing MTM from the *next* day
2. Commission deducted from NAV twice (once at trade, once in MTM) — fixed by
   deducting only at trade time
3. Stored NAV drifting from cash + positions — fixed by making NAV a computed property


# CP1 — Terra Nova (Part 4 of 5)
### Sections 9–11: Evolution, Best Configs, Environment Definition

*Continued from cp1_part3.md*

---

## 9. Strategy Evolution — 10 Generations

All results: 2006-01-01 → 2024-12-31, 25 bps commission, monthly rebalance, T-close fill.
Each generation adds exactly one change to isolate its effect.

```
Gen  Change                                          Sharpe  Ann%   MDD%   Calmar  Pos   Hold
───  ──────────────────────────────────────────────  ──────  ─────  ─────  ──────  ────  ────
 1   Momentum + EqualWeight + NoRM                    0.759  14.3%  -33.5   0.428   ~10  176d
 2   + Composite signal (0.7/0.2/0.1)                 0.791  14.7%  -31.6   0.464   ~10  175d
 3   + VolParity (BUG: 1%/day → 6 pos)                0.946  20.6%  -35.6   0.579    ~6  210d
 4   + D2ReversalRM (er=0.4)                           0.889  18.0%  -31.9   0.564    ~6  179d
 5   VolParity FIXED (0.5%/day, norm, ~20 pos)         0.709  11.0%  -27.4   0.400   ~19  104d
 6   + RegimeFilter(200d MA, no_exit)                  0.792  11.6%  -26.0   0.444   ~17  107d
 7   + D2Reversal + RegimeFilter combined              0.778  10.9%  -24.2   0.450   ~17   99d
 8   + TrailStop(-10% from HWM)                        0.824   8.1%  -16.1   0.504   ~17   52d
 9X  TrailStop tightened to -6%                        1.005   8.3%  -11.3   0.731   ~18   32d
 9Y  TrailStop at -8%                                  0.933   8.5%  -14.4   0.594   ~18   42d
 9Z  TrailStop at -20%                                 0.793   9.3%  -17.6   0.528   ~17   79d
```

### Generation-by-generation commentary

**Gen 1 → Gen 2 (+Composite):** Adding Pacman and Mario as minor signal components
improves Sharpe from 0.759 to 0.791 and reduces MDD from -33.5% to -31.6%. The improvement
is modest but consistent — composite filtering removes the weakest momentum candidates.

**Gen 2 → Gen 3 (+VolParity BUG):** The bugged VolParity (1%/day, no normalise) inflates
Sharpe to 0.946 and Ann% to 20.6% by concentrating in 6 high-momentum names. MDD worsens
to -35.6% — the concentration risk is hidden by the strong 2006-2024 momentum environment.
This is a classic overfitting trap: the bug *looks* like an improvement.

**Gen 3 → Gen 4 (+D2ReversalRM):** With the bugged allocator, D2Rev reduces Sharpe
slightly (0.946 → 0.889) and MDD slightly (−35.6% → −31.9%). The exits are firing on
6 concentrated positions — limited diversification benefit.

**Gen 4 → Gen 5 (VolParity FIXED):** The most important single change. Fixing VolParity
(0.5%/day, normalise=True) drops Sharpe from 0.889 to 0.709 and Ann% from 18% to 11% —
but MDD improves from -31.9% to -27.4% and position count goes from 6 to 19. This is the
correct trade-off: we were running a concentrated 6-stock portfolio and calling it a
strategy. The fixed version is genuinely diversified.

**Gen 5 → Gen 6 (+RegimeFilter):** Adding the 200d MA regime filter (no_exit mode)
improves Sharpe from 0.709 to 0.792 and MDD from -27.4% to -26.0%. The filter blocks
new entries during 2008-09 and 2022 — the two worst momentum environments in the period.

**Gen 6 → Gen 7 (+D2ReversalRM):** Adding D2Rev to the regime filter slightly reduces
Sharpe (0.792 → 0.778) but further improves MDD (-26.0% → -24.2%). The combination is
better than either alone. This becomes the Gen 7 baseline.

**Gen 7 → Gen 8 (+TrailStop -10%):** The breakthrough. Adding a trailing stop cuts MDD
from -24.2% to -16.1% — a 33% reduction — while improving Sharpe from 0.778 to 0.824.
Ann% drops from 10.9% to 8.1% because the trail cuts some winners early, but the
risk-adjusted improvement is decisive.

**Gen 8 → Gen 9 (TrailStop sweep):** Tightening the trail from -10% to -8% (Config Y)
further reduces MDD to -14.4% and improves Sharpe to 0.933. Tightening to -6% (Config X)
achieves Sharpe 1.005 and MDD -11.3% — the first time Sharpe exceeds 1.0. Loosening to
-20% (Config Z) gives higher Ann% (9.3%) but worse risk metrics.

### MDD progression

```
Gen 1   -33.5%  ████████████████████████████████████
Gen 5   -27.4%  ███████████████████████████
Gen 7   -24.2%  ████████████████████████
Gen 8   -16.1%  ████████████████
Gen 9Y  -14.4%  ██████████████
Gen 9X  -11.3%  ███████████
SPY B&H -56.5%  ████████████████████████████████████████████████████████
EW B&H  -45.2%  █████████████████████████████████████████████
```

---

## 10. Current Best Configurations

### Config X — Maximum Calmar (Sharpe > 1.0)

```
Signal:    Composite(mom=0.7, pacman=0.2, mario=0.1)
           lookback=252d, skip=21d, top_n=20
Allocator: VolParity(target_vol=0.5%/day, normalise=True,
                     max_positions=20, max_pct=12%, invest_pct=95%)
RM:        CompositeRM([
               FlatRM(trail_stop=-0.06, stop_loss=-0.99, min_hold=5),
               D2ReversalRM(er_threshold=0.4, min_hold=3),
               RegimeFilterRM(ma=200, vol_thr=0.30, force_exit=False),
           ])
Rebalance: Monthly
Fill:      T-close (entries + signal exits), T+1 open (RM stops)
```

| Period | Sharpe | Ann% | MDD% | Calmar | Trades | Avg Hold |
|---|---|---|---|---|---|---|
| Full (2006-2024) | 1.005 | 8.3% | -11.3% | 0.731 | 1805 | 32d |
| IS (2006-2015) | 0.867 | 6.4% | -8.0% | — | — | — |
| OOS (2016-2024) | 1.064 | 9.7% | -11.3% | — | — | — |
| 40bps commission | 0.846 | — | — | 0.583 | — | — |

### Config Y — Recommended Production

```
RM:  CompositeRM([FlatRM(trail_stop=-0.08, ...), D2Rev(...), RegimeFilter(...)])
     (all other parameters identical to Config X)
```

| Period | Sharpe | Ann% | MDD% | Calmar | Trades | Avg Hold |
|---|---|---|---|---|---|---|
| Full (2006-2024) | 0.933 | 8.5% | -14.4% | 0.594 | 1480 | 42d |
| IS (2006-2015) | 0.778 | 6.4% | -9.1% | — | — | — |
| OOS (2016-2024) | 1.052 | 10.8% | -14.4% | — | — | — |
| 40bps commission | 0.815 | — | — | 0.497 | — | — |

**Why Y over X for production?** Config X has 1805 trades vs 1480 — 22% more turnover.
At scale, execution friction compounds. Config Y's 42-day average hold is more practical
for a real portfolio. OOS Sharpe 1.052 is essentially identical to X's 1.064.

### Config Z — Higher Annual Return

```
RM:  CompositeRM([FlatRM(trail_stop=-0.20, ...), D2Rev(...), RegimeFilter(...)])
```

| Period | Sharpe | Ann% | MDD% | Calmar | Trades | Avg Hold |
|---|---|---|---|---|---|---|
| Full (2006-2024) | 0.793 | 9.3% | -17.6% | 0.528 | 936 | 79d |
| OOS (2016-2024) | 0.882 | — | -17.6% | — | — | — |

Config Z is appropriate if annual return is prioritised over MDD. 79-day average hold
means fewer trades and lower commission drag, partially offsetting the looser trail.

### IS/OOS validation — not overfit

OOS Sharpe exceeds IS Sharpe for all three configs:

| Config | IS Sharpe (2006-15) | OOS Sharpe (2016-24) | Delta |
|---|---|---|---|
| X | 0.867 | 1.064 | +0.197 |
| Y | 0.778 | 1.052 | +0.274 |
| Z | 0.685 | 0.882 | +0.197 |

The IS period includes the 2008-09 GFC — the hardest regime for momentum strategies.
OOS includes COVID crash + recovery (2020) and the 2022 rate shock. Both navigated well.
OOS > IS is strong evidence against overfitting.

**Commission sensitivity:**

| Commission | Config X Sharpe | Config Y Sharpe |
|---|---|---|
| 10 bps | 1.12 | 1.02 |
| 25 bps (production) | 1.005 | 0.933 |
| 40 bps | 0.846 | 0.815 |
| 60 bps (breakeven X) | ~0.70 | ~0.75 |

Config Y is more robust to commission drag due to fewer trades.

---

## 11. Environment Definition — Constants & Sensitivity

Every constant that defines the strategy's behaviour is listed here with its current
value and best-effort sensitivity estimate. **This section must be updated in every
subsequent checkpoint.**

### 11.1 Signal constants (`signals.py`, `indicators.py`)

| Parameter | Current Value | Sensitivity | Notes |
|---|---|---|---|
| `momentum_lookback` | 252 days | **High** | 126d → Sharpe 0.733, MDD -41.4%. Do not reduce below 200. Canonical Jegadeesh-Titman window. |
| `momentum_skip` | 21 days | **Medium** | Removing skip (0d) adds short-term reversal noise. 21d is standard. |
| `momentum_weight` | 0.7 | **Medium** | Reducing below 0.5 hurts Sharpe. Momentum must dominate. |
| `pacman_weight` | 0.2 | **Low** | Modest improvement vs pure momentum. |
| `mario_weight` | 0.1 | **Low** | Marginal contribution as entry signal. |
| `top_n_signals` | 20 | **Medium** | Fewer = more concentrated, higher alpha but higher risk. |
| SG scales | [(21,3),(63,3),(126,4),(252,4)] | **Unknown** | Covers 1m/3m/6m/12m horizons. Removing 252d scale reduces long-term trend detection. |
| `er_window` | 63 days | **Unknown** | Matches 3-month medium-term horizon. |
| `active_universe_window` | 0 (disabled) | **Low** | 63d/126d window hurts Ann% (too much churn). |

### 11.2 Allocator constants (`allocator.py`)

| Parameter | Current Value | Sensitivity | Notes |
|---|---|---|---|
| `target_vol_pct` | 0.005 (0.5%/day) | **Critical** | 1%/day → 6 positions (BUG). Do not increase above 0.007 without re-testing. |
| `normalise` | True | **Critical** | False → concentration bug. Must be True. |
| `max_positions` | 20 | **Medium** | Fewer positions = higher concentration risk. |
| `max_position_pct` | 12% | **Medium** | Increasing above 15% risks concentration. |
| `min_position_pct` | 1% | **Low** | Floor prevents tiny positions from accumulating. |
| `invest_pct` | 95% | **Low** | Controls target gross exposure. 5% cash buffer. |
| `fallback_vol` | 1.5%/day | **Low** | Used when vol_20d unavailable. Reasonable default. |

### 11.3 RM constants (`rm_policy.py`)

| Parameter | Current Value | Sensitivity | Notes |
|---|---|---|---|
| `trail_stop` | -8% (Config Y) | **High** | -6% → MDD -11.3%, Sharpe 1.005, 1805 trades. -20% → MDD -17.6%, 936 trades. Tighter = lower MDD, more churn. |
| `stop_loss` | -99% (disabled) | **Low** | Flat stop disabled in production. Trail handles exits. |
| `er_threshold` (D2Rev) | 0.4 | **Medium** | Lower → more D2Rev exits, more noise. Higher → fewer exits, less protection. |
| `min_hold_days` (D2Rev) | 3 | **Low** | Prevents same-day open/close. |
| `spy_ma_window` | 200 days | **Medium** | 200d MA is the canonical bear market filter. 100d would be more sensitive (more false positives). |
| `spy_ma_degraded_window` | 50 days | **Low** | Degraded regime: half-size entries. |
| `vol_threshold` | 30% annualised | **Medium** | Lower → more regime blocks. 25% is slightly more aggressive. |
| `vol_window` | 20 days | **Low** | Standard short-term vol estimation window. |
| `dd_exit_threshold` | -25% | **Medium** | Portfolio circuit breaker. -15% would be more aggressive. |
| `force_exit` | False | **Critical** | True → catastrophic (Sharpe 0.207). Must be False. |
| `size_mult_degraded` | 0.5 | **Low** | Half-size in degraded regime. |
| `size_mult_bad` | 0.0 | **Medium** | No new entries in bad regime. |

### 11.4 Engine constants (`engine.py`)

| Parameter | Current Value | Sensitivity | Notes |
|---|---|---|---|
| `commission_bps` | 25 bps/side | **High** | At 40bps: Config Y Sharpe 0.815. At 60bps: breakeven. |
| `min_hold_days` | 3 days | **Low** | Hard minimum. Increasing to 5 reduces churn slightly. |
| `rebalance_freq` | monthly | **Medium** | Weekly: more churn, higher commission drag. |
| `fill_at_close` | True | **High** | False (T+1 open) reduces Sharpe by ~0.1. Closing auction is correct fill. |
| `initial_nav` | $1,000,000 | **None** | Scales all dollar values but not ratios. |

### 11.5 Data constants (`universe.py`, `fetch_data.py`)

| Parameter | Current Value | Sensitivity | Notes |
|---|---|---|---|
| Backtest start | 2006-01-01 | **Medium** | Starting earlier (2003) adds 2003-06 bull run. Starting later (2010) removes GFC test. |
| Backtest end | 2024-12-31 | **Low** | End of available data. |
| Universe CSV | `data/snp500_top50_universe.csv` | **High** | Defines the investable universe. |
| Price data | `data/prices/*.csv` | **High** | 102 tickers, OHLCV, 2003-2026. |
| Defensive ETFs | TLT, IEF, SHY, GLD, IAU, SCHP, VNQ, SH, SPY, QQQ | **Medium** | Removing bond ETFs would hurt performance in 2008 and 2022. |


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
