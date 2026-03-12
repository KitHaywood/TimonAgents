# TimonSignalLab — Research Plan

**Created**: February 2026  
**Purpose**: Clean-room research environment for rebuilding derivative-based trading signals (Mario/Pacman) on a sound accounting foundation, with an expanded universe, dynamic risk management, and Rust acceleration where needed.

This is a **separate workspace** from `TimonInvestmentModel`. The production realtime stack lives there. This lab exists to explore signal design without risk of polluting production code.

---

## Table of Contents

1. [Why a New Folder](#1-why-a-new-folder)
2. [What We Know — Honest Audit Summary](#2-what-we-know--honest-audit-summary)
3. [Accounting Rules — Non-Negotiable](#3-accounting-rules--non-negotiable)
4. [The Core Thesis](#4-the-core-thesis)
5. [Indicator Design — Expanded Derivative Space](#5-indicator-design--expanded-derivative-space)
6. [Universe Design — 50 Model, 20 Trade](#6-universe-design--50-model-20-trade)
7. [Portfolio Allocation](#7-portfolio-allocation)
8. [Risk Management — Dynamic and Pluggable](#8-risk-management--dynamic-and-pluggable)
9. [Data Acquisition](#9-data-acquisition)
10. [Execution Sequence](#10-execution-sequence)
11. [Benchmarks and Reporting Standards](#11-benchmarks-and-reporting-standards)
12. [Rust Acceleration Plan](#12-rust-acceleration-plan)
13. [File Structure and Setup](#13-file-structure-and-setup)

---

## 1. Why a New Folder

The `TimonInvestmentModel` codebase has accumulated significant complexity: a production realtime stack (Arroyo/Kafka), a PostgreSQL schema, Docker Compose services, and 22 years of backtest history. The signal research in `mario_search/comb_signal_lab/` has grown to ~130k lines in a single file (`combined_analysis.py`) and is tightly coupled to that infrastructure.

This lab starts clean:
- No database dependency — all data is flat CSV files
- No Docker — pure Python + optional Rust
- Modular by design — indicators, portfolio, RM are separate modules from day one
- Auditable — every data file has a provenance record; every backtest result is reproducible from a single command

---

## 2. What We Know — Honest Audit Summary

### The Audit Trail

The original Mario+Pacman strategy reported **Sharpe 2.40, 40% annualised, 10% MDD** over 22 years. This was entirely an artefact of compounding accounting errors:

| Bug | Effect |
|-----|--------|
| **Exit-day MTM omission** | Stop-loss exits deleted positions before P&L was captured. 465 exits × ~3% omitted loss each = geometric explosion over 22 years |
| **Same-bar signal-and-fill** | Signal computed from today's close, filled at today's close — impossible in practice |
| **Short HWM inversion** | Trailing stops fired on winning shorts, not losing ones |
| **Rolling entry_price reset** | Held-position MTM was always zero; equity curve only moved on exits |

After all fixes: **Mario+Pacman gross alpha ≈ 0** at 0bps commission. The signal has no edge in its current form.

### What Does Have Alpha

**12-1 month cross-sectional momentum** (Jegadeesh & Titman 1993):
- Sharpe 0.87, 7.4% ann, 18.6% MDD at 25bps on S&P top-10
- Genuine but modest — S&P B&H is Sharpe 1.02, 19.7% ann, 37% MDD
- Low beta (0.28) — a genuinely different return stream from the market
- Robust across parameter variations (Sharpe 0.76–0.87 across 81 parameter combos)

### Why Mario/Pacman Failed (Not Why the Concept Is Wrong)

The EMA-MACD derivative implementation at **daily frequency** on **10 pre-selected momentum stocks** fails because:
1. EMA is a leaky integrator, not a proper derivative estimator — d₂ from MACD differences amplifies noise quadratically
2. Daily frequency → ~2400 trades/22yr → ~5.5%/yr commission drag against ~0% gross alpha
3. Top-10 S&P universe has almost no cross-sectional dispersion — all 10 are trending up most of the time

**The concept (derivatives of a smooth price model → trend + curvature signals) is not disproven.** We tested it at the wrong frequency, on the wrong universe, with a poor price model.

---

## 3. Accounting Rules — Non-Negotiable

These rules are enforced in code, not just in reporting. Any backtest that violates them is invalid.

### Signal Timing
- **Signal computed from T-1 close** — all indicators use yesterday's closing price only
- **Fill at T open** — entries and exits execute at today's opening price
- Signal is fully observable before the open; no same-bar look-ahead

### Mark-to-Market
- **MTM runs BEFORE any exits** at the top of each day's processing loop
- For positions entered today: MTM = open → close (open is the fill price)
- For held positions: MTM = prev_close → close (full overnight move captured)
- Exit-day P&L is always captured — the position is MTM'd first, then removed

### Minimum Holding Period
- **Hard minimum: 3 calendar days** — enforced in the engine, not filtered in reporting
- No position opened and closed within 3 days regardless of signal

### Commission
- **Floor: 25bps per side** (50bps round-trip)
- Never test below 15bps
- Always report gross AND net returns

### Direction-Aware Risk Management
- Long: HWM = highest price seen; stop/trail = (current - entry) / entry
- Short: HWM = lowest price seen; stop/trail = (entry - current) / entry
- RM logic unit-tested for both directions separately

### Reconciliation
- Trade-level P&L must reconcile with portfolio equity curve at end of each day
- Any divergence > 0.01% of NAV is a hard error, not a warning

---

## 4. The Core Thesis

**Premise**: Price turning points and trend persistence can be detected by monitoring the *derivatives* of a smooth model fitted to recent prices.

| Indicator | Symbol | What It Measures | Signal Type |
|-----------|--------|-----------------|-------------|
| **d₁** (velocity) | f'(t) | Price momentum — is the trend up or down? | Trend (Pacman) |
| **d₂** (acceleration) | f''(t) | Curvature — is the trend *changing*? | Reversal (Mario) |
| **κ** (kappa) | d₂ / (1+d₁²)^1.5 | Scale-invariant curvature | Reversal (Mario) |
| **ER** (efficiency ratio) | \|net displacement\| / Σ\|bar moves\| | Trend quality — is d₁ meaningful? | Gate |

### The d₁/d₂ Quadrants

```
d₁ > 0, d₂ > 0  →  Uptrend accelerating     →  Strong Long (Pacman + Mario agree)
d₁ > 0, d₂ < 0  →  Uptrend decelerating     →  Hold / Reduce (exit candidate)
d₁ < 0, d₂ < 0  →  Downtrend accelerating   →  Strong Short (if enabled)
d₁ < 0, d₂ > 0  →  Downtrend decelerating   →  Potential turn (Mario reversal signal)
```

### Why the Previous Implementation Failed

The EMA-MACD approach computes:
```
d1 = EMA_fast(price) - EMA_slow(price)
d2 = d1 - EMA(d1)
```
This is a difference of differences of exponentially-weighted sums — not a derivative of a smooth model. It amplifies high-frequency noise quadratically. The correct approach fits a smooth model first, then differentiates analytically.

---

## 5. Indicator Design — Expanded Derivative Space

### 5.1 Better Price Models

#### Savitzky-Golay (SG) Filter — Primary Recommendation

Fits a polynomial of degree `k` to a window of `n` points via convolution. The d₁ and d₂ kernels are precomputed constants — no per-bar fitting, no boundary effects. This is exactly what Mario was trying to do with polynomial fitting, done correctly as a linear filter.

```
SG(price, n, k) → smooth price
d1_SG = SG_d1_kernel ⊗ price   (convolution with derivative kernel)
d2_SG = SG_d2_kernel ⊗ price   (convolution with second-derivative kernel)
```

Tuning parameters:
- `n=21, k=3` — short-term (1 month)
- `n=63, k=3` — medium-term (3 months)
- `n=126, k=4` — long-term (6 months)
- `n=252, k=4` — very long-term (12 months)

**Academic basis**: Savitzky & Golay (1964); standard in signal processing for derivative estimation from noisy data.

#### Kalman Filter (Local Linear Trend)

State vector `[level, velocity]`. The velocity state *is* d₁ directly. The Kalman gain adapts to regime changes. Uncertainty estimates can gate signals.

**Academic basis**: Kalman (1960); Harvey (1989) for financial time series.

#### Hodrick-Prescott (HP) Filter

Decomposes price into trend + cycle components. The cycle component is itself a mean-reversion signal (Mario-type).

**Academic basis**: Hodrick & Prescott (1997).

### 5.2 Trend Indicators (Pacman-type, d₁ signals)

| Indicator | Formula | Academic Basis |
|-----------|---------|----------------|
| **Efficiency Ratio (ER)** | `\|close[t] - close[t-n]\| / Σ\|close[i] - close[i-1]\|` | Kaufman (1995) — measures trendiness. High ER = trending, low = choppy |
| **Hurst Exponent (rolling)** | R/S analysis over rolling window | H > 0.5 = trending, H < 0.5 = mean-reverting. Mandelbrot & Wallis (1969) |
| **Adaptive Trend Index** | ER-weighted d₁ from SG filter | Combines trend direction with trend quality |
| **Consecutive close direction** | Count of consecutive bars where close > open | Measures sustained buying pressure |
| **Multi-scale d₁ agreement** | Fraction of SG scales where d₁ > 0 | Trend persistence across timescales (Moskowitz et al. 2012) |

### 5.3 Reversal Indicators (Mario-type, d₂ signals)

| Indicator | Formula | Academic Basis |
|-----------|---------|----------------|
| **Kappa (curvature)** | `d2 / (1 + d1²)^1.5` | Scale-invariant curvature; in codebase but never properly tested post-fairness-fix |
| **Concavity flip** | Sign change of d₂ (zero-crossing of acceleration) | The exact moment a trend starts decelerating |
| **Price-model divergence** | `(price - kalman_level) / kalman_uncertainty` | Mean-reversion signal when price pulls away from smooth trend |
| **Deceleration ratio** | `d2_short / \|d2_long\|` | Short-scale deceleration against long-scale trend |
| **SG d₂ cross-sectional rank** | Rank of d₂ across universe | Cross-sectional version of Mario |

### 5.4 Volume Indicators

| Indicator | Formula | Academic Basis |
|-----------|---------|----------------|
| **Volume-weighted d₁** | `Σ(vol_i × price_change_i) / Σvol_i` | Blume, Easley & O'Hara (1994) |
| **Volume-price divergence** | Price new high AND volume declining | Lee & Swaminathan (2000) |
| **Relative volume z-score** | `(vol_t - vol_ma) / vol_std` | Identifies unusual activity days |
| **Candlestick body ratio** | `\|close - open\| / (high - low)` | Bar conviction. Nison (1991) |
| **OBV (On-Balance Volume)** | Cumulative ±volume based on close direction | Granville (1963) |

### 5.5 Multi-Scale Blending Framework

```
For each scale s in [21d, 63d, 126d, 252d]:
    d1_s, d2_s = SG_derivatives(price, n=s, k=3 or 4)
    er_s = efficiency_ratio(price, n=s)

Pacman score = Σ_s [ w_s × sign(d1_s) × er_s ]   (trend persistence, ER-gated)
Mario score  = Σ_s [ w_s × d2_s × er_s ]           (acceleration, ER-gated)
```

Blending modes: `zscore_avg`, `rank_avg`, `hierarchical` (long-scale sets regime, short-scale times entry), `er_weighted`.

### 5.6 Key Architectural Insight: Mario as Exit, Not Entry

- **Momentum selects the universe** (which 20 of 50 to hold) — monthly frequency
- **Pacman (d₁ > 0, ER > threshold)** confirms trend at entry
- **Mario (d₂ reversal)** times the *exit* — exit when d₂ flips from positive to negative, gated by ER
- **Minimum hold: 3 days** regardless

This avoids the churn problem. Entries are monthly-frequency; exits are event-driven but gated. Expected holding period: 20-60 days.

---

## 6. Universe Design — 50 Model, 20 Trade

### Why Top-10 Failed for Secondary Signals

The S&P top-10 is pre-selected for momentum. All 10 are near 52-week highs, all have positive d₁. Almost no cross-sectional dispersion for derivative signals to exploit.

### Equity Component

Point-in-time S&P 500 top-50 by market cap, from `sp500_top50_by_year_marketcap_rank_proxy_2000_2025_mixed_coverage.csv`:
- Ranks 1-20 for years 2000-2005 (sparse coverage — noted in results)
- Ranks 1-50 for 2006-2025 (full coverage)
- **2008 is fully covered** (ranks 1-50)
- Survivorship bias caveat: known limitation for equity component; noted in all results

### Defensive / Anti-Correlated Component

| Ticker | Instrument | Crash performance | Inception |
|--------|-----------|-------------------|-----------|
| TLT | iShares 20yr Treasury | 2008: +34%, 2020: +20%, 2022: -26% | 2002 |
| IEF | iShares 7-10yr Treasury | Moderate duration | 2002 |
| SHY | iShares 1-3yr Treasury | Near-cash | 2002 |
| GLD | SPDR Gold | 2008: +5%, 2020: +25% | 2004 |
| IAU | iShares Gold | Alternative to GLD | 2005 |
| SCHP | Schwab TIPS | Inflation-protected | 2010 |
| VNQ | Vanguard REITs | Real assets | 2004 |
| SH | ProShares Short S&P (1x) | Direct hedge; 1x only | 2006 |
| SPY | SPDR S&P 500 | Benchmark + regime indicator | 1993 |
| QQQ | Invesco Nasdaq-100 | Tech-heavy benchmark | 1999 |

**Note on SH**: 1x inverse only. No leveraged inverse ETFs (SDS, SPXU) — leverage decay makes them unsuitable for multi-day holding.

**Note on TLT in 2022**: TLT fell -26% in 2022 (rate hike year). It is not a permanent safe haven — it is a signal-driven position like any other. The model must be able to exit it when d₁ turns negative.

### Selection Logic (20 from 50)

1. Compute signal score for all 50 securities
2. Rank by signal score (descending)
3. Long top 20 by score
4. Soft constraint: if equity d₁ ensemble is negative on >50% of equity universe, ensure at least 2 defensive positions are in the top 20
5. Hard cap: no single position > 12% of portfolio
6. Report sector concentration in all output

### Point-in-Time Universe Construction

For each backtest date `t`:
- Eligible equity universe = all tickers that appeared in the top-50 for year(t) OR year(t-1)
- Tickers with no price data for date `t` are excluded
- This prevents look-ahead bias in universe selection

---

## 7. Portfolio Allocation

### Target: ~75% Average Exposure

With 20 positions at 5% base weight, the portfolio is 100% deployed when full. Defensive instruments ensure there is always something to be long — the model rotates *into* defensives rather than *out of* everything.

### Conviction-Weighted Allocation

```
Base weight: 5% per position (20 positions = 100%)

Conviction overlay (applied at entry, never reweighted):
  - Strong (d₁ + d₂ + volume all agree, ER > 0.5):  7%
  - Standard (2 of 3 indicators agree):               5%
  - Weak (ER < 0.3, or only 1 indicator agrees):      3%
  - Defensive (TLT/GLD/SHY in risk-off):              5%, up to 10%

When < 20 signals fire: scale up remaining positions proportionally, cap at 12% per position
```

### Allocator Variants to Test

| Mode | Description |
|------|-------------|
| `equal_weight` | 5% per position, scale up when < 20 fire |
| `conviction_weight` | Conviction-weighted as above |
| `kelly_fractional` | 25% Kelly per position (sanity check only) |
| `salami_v2` | Never trim winners; size new positions from available cash |
| `vol_parity` | Weight inversely proportional to 20-day realised vol |

**Note on Sharpe vs Exposure**: A strategy with Sharpe 1.5 but 20% average exposure is not better than Sharpe 0.9 with 75% exposure — the former is a leveraged cash account. Always report average exposure alongside Sharpe. The benchmark for comparison is EW Buy-and-Hold of the same universe (100% exposed by definition).

---

## 8. Risk Management — Dynamic and Pluggable

### Architecture

```python
class RMPolicy:
    def should_exit(self, position: dict, market_state: dict) -> tuple[bool, str]: ...
    def position_size_multiplier(self, signal: dict, market_state: dict) -> float: ...
    def update(self, dt, portfolio_state: dict) -> None: ...
```

### Why Flat Thresholds Underperform

A -10% stop on a stock with 30% annual vol is only 0.33 standard deviations — it fires on noise constantly. The RM sweep confirmed: tight stops (-5%) destroy performance; -10% helps marginally; off is nearly as good. The problem is not the concept of stops — it is that flat thresholds ignore each stock's actual volatility.

### RM Variants to Implement and Test

| Variant | Logic | Notes |
|---------|-------|-------|
| `flat` | Fixed stop/trail/hurdle | Keep for comparison baseline |
| `atr_scaled` | Stop = `-k × ATR(14) / entry_price` | Adapts to each stock's actual volatility. Wilder (1978). Start k=1.5 |
| `vol_scaled` | Stop = `-k × rolling_std(20d) × √holding_days` | Scales with vol and holding period |
| `consecutive_close` | Exit long if N consecutive bars have close < open | Detects sustained selling pressure. Start N=3 |
| `volume_spike` | Exit if relative volume > 3σ AND price down > 2% | Detects institutional distribution |
| `d2_reversal` | Exit long when SG d₂ flips from positive to negative, gated by ER | Mario signal as exit timing — the key architectural insight |
| `er_gate` | Reduce position size to 50% when ER < 0.3 | Don't hold full size in non-trending conditions |
| `drawdown_conditional` | Portfolio DD > 10%: new positions at 50% size; > 15%: 25% size | Reduces exposure during bad periods |

---

## 9. Data Acquisition

### Script: `fetch_data.py`

A single, auditable, once-and-done script. Run once with `MASSIVE_API_KEY` set. Idempotent — safe to re-run; skips already-fetched tickers.

**What it fetches**:
1. Daily OHLCV (adjusted) for all equity tickers from the top-50 CSV
2. Daily OHLCV for defensive ETFs: TLT, IEF, SHY, GLD, IAU, SCHP, VNQ, SH, SPY, QQQ
3. Earnings dates per equity ticker (Polygon `list_ticker_events`)
4. Sector/industry per equity ticker (Polygon `get_ticker_details`)

**What it writes**:
- `data/prices/<TICKER>.csv` — columns: date, open, high, low, close, volume
- `data/earnings.csv` — columns: ticker, earnings_date, fiscal_period
- `data/sectors.csv` — columns: ticker, sector, industry, sic_code
- `data/manifest.json` — ticker, date_range, row_count, fetch_ts, status (ok/error/skipped)

**Ticker normalisation applied**:
- `BRKB` → `BRK.B` (Polygon dot notation)
- `FB` → `META` (renamed Oct 2021; Polygon serves full history under META)
- `VISA` → `V` (duplicate; V is correct)
- `GOOGL` and `GOOG` both fetched separately

**Tickers skipped** (defunct/unresolvable — see full list in `fetch_data.py` SKIP_TICKERS set).

### Date Range
- Start: `2000-01-01`
- End: today (script uses `datetime.today()`)
- Adjusted: True (split and dividend adjusted)

---

## 10. Execution Sequence

### Phase 1: Data Foundation
1. Copy files from `TimonInvestmentModel` (see Section 13)
2. Set `MASSIVE_API_KEY` environment variable
3. Run: `python fetch_data.py`
4. Validate: check `data/manifest.json` for errors; spot-check AAPL 2008 (~252 rows), TLT 2008 (~252 rows)

### Phase 2: Indicators (`indicators.py`)
1. Implement SG filter d₁/d₂, Kalman velocity, ER, Hurst, candlestick body ratio, consecutive close direction, volume-weighted d₁
2. Unit test each against known series (sine wave, linear ramp, random walk)
3. No backtest yet — validate indicators visually

### Phase 3: Engine (modular)
1. `engine.py` — portfolio simulation loop with strict accounting rules
2. `rm_policy.py` — `RMPolicy` base class + `FlatRM`, `ATRScaledRM`, `D2ReversalRM`
3. `allocator.py` — `EqualWeight`, `ConvictionWeight`, `VolParity`
4. `universe.py` — point-in-time universe construction from the CSV
5. Run baseline: momentum-only, 20 positions, flat RM — confirm Sharpe ~0.8-0.9

### Phase 4: New Signal Integration
1. SG d₁/d₂ as Pacman/Mario signal variants
2. `D2ReversalRM` as exit timing within momentum positions
3. Multi-scale SG ensemble (4 scales × blending modes)
4. Volume confirmation layer

### Phase 5: Sweep and Optimise
1. Full parameter sweep on expanded universe
2. Always benchmark against S&P B&H and EW B&H
3. Report: Sharpe, Calmar, Sortino, avg exposure, trade count, gross AND net

### Phase 6: Rust Acceleration (only if needed)
- Trigger: Python sweep takes > 30 minutes per run
- Port: indicator computation (SG filter, Kalman, ER) to Rust
- Keep: portfolio/RM/reporting logic in Python
- Interface: Rust produces per-ticker indicator arrays as numpy arrays via PyO3

---

## 11. Benchmarks and Reporting Standards

Every result table must include:

| Column | Description |
|--------|-------------|
| Sharpe | Annualised Sharpe ratio |
| Ann% | Annualised return (net of commission) |
| Ann% gross | Annualised return (before commission) |
| MDD% | Maximum drawdown |
| Calmar | Ann% / MDD% |
| Sortino | Downside-deviation Sharpe |
| Avg exposure | Average % of capital deployed |
| Trades | Total round-trip trades |
| Avg hold | Average holding period in days |
| Win rate | % of trades with positive P&L |
| Win/loss | Average win / average loss |
| S&P B&H | S&P 500 buy-and-hold Sharpe (same period) |
| EW B&H | Equal-weight universe buy-and-hold Sharpe (same period) |

**Never optimise for Sharpe alone.** High Sharpe with low exposure is a leveraged cash account. The goal is high Calmar with high average exposure.

**Always report the benchmark comparison.** A strategy with Sharpe 0.9 that beats EW B&H Sharpe 0.7 is genuinely adding value. A strategy with Sharpe 1.2 that underperforms EW B&H Sharpe 1.4 is not.

---

## 12. Rust Acceleration Plan

With 50 securities, 4 scales, and 5500 bars, the indicator computation is ~3.3M operations per backtest. Python will be adequate for single runs but slow for parameter sweeps (>100 configs).

**Proposed split**:
- **Rust**: indicator computation (SG filter, Kalman, ER, Hurst) — pure numerical, no pandas needed, trivially vectorisable
- **Python**: portfolio construction, RM, reporting — stays readable and flexible

**Interface**: Rust extension via PyO3, exposing:
```python
import timon_indicators  # Rust extension
d1, d2 = timon_indicators.sg_derivatives(prices, n=63, k=3)
velocity = timon_indicators.kalman_velocity(prices, q=0.01, r=0.1)
er = timon_indicators.efficiency_ratio(prices, n=63)
```

**Only move to Rust when Python sweep takes > 30 minutes per run.** Start in Python, profile, then port the hot path. The SG filter is particularly Rust-friendly: it is a fixed convolution (precomputed kernel × price window), no branching, trivially vectorisable. Expected speedup: 50-100× for the indicator layer.

---

## 13. File Structure and Setup

### Directory Layout

```
TimonSignalLab/
├── PLAN.md                          # This file
├── fetch_data.py                    # Once-and-done data acquisition script
├── indicators.py                    # SG, Kalman, ER, Hurst, volume indicators
├── engine.py                        # Portfolio simulation loop
├── rm_policy.py                     # RMPolicy base class + variants
├── allocator.py                     # Allocation modes
├── universe.py                      # Point-in-time universe construction
├── sweep.py                         # Parameter sweep harness
├── requirements.txt                 # Python dependencies
├── data/
│   ├── prices/                      # One CSV per ticker: date,open,high,low,close,volume
│   ├── earnings.csv                 # ticker,earnings_date,fiscal_period
│   ├── sectors.csv                  # ticker,sector,industry,sic_code
│   └── manifest.json                # Data provenance record
├── results/                         # Sweep output CSVs
└── rust_ext/                        # Rust extension (Phase 6 only)
    ├── Cargo.toml
    └── src/
        └── lib.rs
```

### Files to Copy from TimonInvestmentModel

Copy the following into `TimonSignalLab/` (read-only reference — do not modify originals):

```bash
# Universe definition CSV
cp /home/kit/TimonInvestmentModel/sp500_top50_by_year_marketcap_rank_proxy_2000_2025_mixed_coverage.csv \
   /home/kit/TimonSignalLab/data/snp500_top50_universe.csv

# Existing price data (saves re-fetching tickers we already have)
cp /home/kit/TimonInvestmentModel/mario_search/signal_lab/data/*.csv \
   /home/kit/TimonSignalLab/data/prices/

# Reference: existing indicator implementations (do not import directly — use as reference)
cp /home/kit/TimonInvestmentModel/mario_search/comb_signal_lab/alpha_signals.py \
   /home/kit/TimonSignalLab/reference/alpha_signals_ref.py
cp /home/kit/TimonInvestmentModel/mario_search/comb_signal_lab/multiscale_d2.py \
   /home/kit/TimonSignalLab/reference/multiscale_d2_ref.py
cp /home/kit/TimonInvestmentModel/mario_search/comb_signal_lab/multiscale_pacman.py \
   /home/kit/TimonSignalLab/reference/multiscale_pacman_ref.py

# Reference: audit findings (important context)
cp /home/kit/TimonInvestmentModel/mario_search/signal_lab/BACKTEST_AUDIT_FINDINGS.md \
   /home/kit/TimonSignalLab/reference/BACKTEST_AUDIT_FINDINGS.md
```

### Python Environment

Use the existing venv from `TimonInvestmentModel` — it already has all required packages:

```bash
# Activate
source /home/kit/TimonInvestmentModel/.venv/bin/activate

# Required packages (already installed):
# numpy, pandas, matplotlib, scipy, polygon-api-client
```

### Environment Variables

```bash
export MASSIVE_API_KEY=<your_key>   # Required for fetch_data.py
```

---

*Last updated: February 2026*
*Source of truth: `fetch_data.py`, `indicators.py`, `engine.py` in this directory*
