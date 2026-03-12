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
