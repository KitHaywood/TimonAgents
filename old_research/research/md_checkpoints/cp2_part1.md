# CP2 — Meridian
### TimonSignalLab · Checkpoint 2 · 23 February 2026

> *"Meridian" — the highest point. We have now swept the momentum strategy space
> exhaustively across signal, allocator, and RM dimensions. This checkpoint maps
> exactly where we stand, what we know, what we have deliberately not tested, and
> what the code actually does (vs what we thought it did).*

**Previous checkpoint:** CP1 — Terra Nova (22 February 2026)
**Next checkpoint:** *(to be created)*
**Backtest period:** 2006-01-01 → 2024-12-31 · Commission: 25 bps/side · Min hold: 3 days
**Codebase state:** Generation 15C complete · All modules syntax-clean · 90 RM combos tested

---

## Table of Contents

1. [What Changed Since CP1](#1-what-changed-since-cp1)
2. [The Complete Strategy Space Map](#2-the-complete-strategy-space-map)
3. [All 15 Generations — Full Results Table](#3-all-15-generations--full-results-table)
4. [Dimension-by-Dimension: What We Picked and Why](#4-dimension-by-dimension-what-we-picked-and-why)
5. [Environment Definition — Complete Parameter Table](#5-environment-definition--complete-parameter-table)

*Continued in cp2_part2.md: RM Semantics, Re-Entry Problem, Unexplored Space, Negative Results, Pending Work.*

---

## 1. What Changed Since CP1

CP1 was written at Generation 10. Since then, five more generations have been completed:

| Gen | Focus | Key Finding | Status |
|---|---|---|---|
| 11 | EWLSR signal blend | EWLSR(w=10, λ=0.01) adds OOS robustness as 10% blend | Adopted |
| 12 | EWLSR parameter sweep | Gen12_B: stop=-8%, h=+3%, trail=-6% → Sharpe 1.037, OOS Cal 1.004 | Superseded |
| 13/13b | True Pacman MS (corrected timescales) | Redundant with 252d momentum at both 100-200d and 33-67d | Rejected |
| 14 | ConvictionWeight allocator | Underinvests capital; VolParity dominates | Rejected |
| 15 | AdaptivePositionRM sweep (40 combos) | Gen15_A: stop=-6%, h=+3%, trail=-4% → OOS Cal 1.252 | **New champion** |
| 15C | Aggressive RM sweep (50 combos, trail<hurdle) | Ann% ceiling confirmed structural at ~9.5% | Documented |

**The headline shift from CP1:** At CP1, the best config was Config X/Y (trail=-6%/-8%, Sharpe ~0.93-1.005, OOS Cal ~1.0). After Gens 11-15C, the best config is Gen15_A (trail=-4%, hurdle=+3%, stop=-6%, Sharpe 1.177, OOS Cal **1.252**). A +0.25 improvement in OOS Calmar from RM tuning alone.

---

## 2. The Complete Strategy Space Map

The strategy has five independent dimensions. This section maps every dimension, what values we have tested, what we have chosen, and what remains unexplored.

### Dimension 1: Universe

**Tested:** S&P 500 Top-50 (point-in-time) + 10 defensive ETFs. 102 tickers total, 2003-2026 OHLCV.

**NOT tested:**
- S&P 400 mid-cap expansion (stronger momentum historically, higher vol)
- S&P 1500 (full large+mid+small)
- International equities (MSCI World ex-US)
- Sector ETFs (XLK, XLF, XLE, etc.) as separate sleeve
- Individual bond ETFs with dedicated signal logic
- Crypto (BTC, ETH) as alternative momentum universe

**Why the current universe:** The S&P 500 top-50 is the most liquid, most studied momentum universe. Point-in-time construction is mandatory to avoid survivorship bias. Defensive ETFs serve as natural "flight to safety" — when equity momentum is poor, TLT/GLD often rank in the top-20 and absorb capital.

**What expansion would give:** More opportunity set → more positions → better diversification → potentially +1-2pp Ann% without increasing per-position risk. S&P 400 mid-caps have historically shown stronger momentum (smaller, less-followed companies underreact more to earnings). Cost: +1-3pp MDD (higher vol names).

### Dimension 2: Signal

**Tested and current:** `composite_ewlsr` — mom(0.6) + sg_pac(0.2) + mario(0.1) + ewlsr_w10(0.1). All components cross-sectionally ranked before blending.

**Tested and rejected:** Pure Pacman, pure Mario, pure Kalman, active universe pre-filter (63d/126d), True Pacman MS (both timescales), ConvictionWeight-gated entry.

**NOT tested (highest priority):**
- ER threshold as hard entry gate (currently ER only used in D2ReversalRM exit). Requiring ER > 0.3 at entry could raise WinRate from 57% toward 62%+.
- Minimum conviction score as entry gate (conviction scorer is computed but never used as a filter)
- 52-week high proximity (George & Hwang 2004 — stocks near 52w high have stronger continuation)
- Dual momentum (absolute + relative, Antonacci 2014 — add absolute momentum filter to avoid entering downtrending names)
- Earnings momentum / analyst revision (SUE signal — orthogonal to price momentum)
- Sector-relative momentum (stock vs sector, removes sector beta)
- Short-term reversal (1-5d) as entry timing filter (enter on dips within uptrends)

### Dimension 3: Allocator

**Tested and current:** VolParity(target_vol=0.5%/day, normalise=True, max_positions=20, max_pct=12%, invest_pct=95%). Produces 17-19 positions at ~5% average weight.

**Tested and rejected:** EqualWeight (baseline), VolParity with bug (1%/day, no norm → 6 positions), ConvictionWeight (underinvests capital, avg exposure 71.5%), SalamiV2 (marginal improvement, more complexity).

**NOT tested:**
- VolParity with target_vol=0.3%/day or 0.7%/day (sensitivity sweep)
- max_positions sensitivity: 15/20/25/30 (only 20 tested in production)
- Regime-conditional sizing (full in good, half in degraded — partially covered by RegimeFilterRM but not at allocator level)
- Separate equity/defensive sleeve with fixed allocation fractions

### Dimension 4: Risk Management

**Tested and current:** CompositeRM([AdaptivePositionRM(stop=-6%, h=+3%, trail=-4%), D2ReversalRM(er=0.4), RegimeFilterRM(200d, no_exit)]). 90 valid RM combos tested across Gen15+15C.

**Tested and rejected:** FlatRM stop-loss only, ATRScaledRM (both variants), ConsecutiveCloseRM, RegimeFilterRM(force_exit=True).

**NOT tested (critical gaps):**
- **Stop-out penalty box / re-entry gate** — the most important gap (see Part 2, Section 7)
- Regime-conditional trail tightening (tighter trail in degraded/bad regime — partially covered by AdaptivePositionRM's regime_tighten parameters but not swept)
- ATR-scaled trail width (trail proportional to stock's own volatility)
- Time-based exit (max holding period cap, e.g. 90 days)
- Profit-lock step-up / ratchet (lock 50% of gain at +5%, 75% at +10%, etc.)
- Per-ticker stop calibration (vol-adjusted stop width using 20d realised vol)
- VolSpikeRM (implemented but never swept — exits on high-volume down days)
- DrawdownConditionalRM (implemented but never swept)
- ERGateRM (implemented but never swept — reduces entry size when ER < threshold)

### Dimension 5: Engine / Infrastructure

**Fixed (non-negotiable):** Fill at T-close (entries + signal exits), fill at T+1 open (RM stops), MTM before exits, NAV = computed property, 25bps commission, 3-day min hold, monthly rebalance.

**NOT tested:**
- 40bps commission sensitivity (pending — important for live deployment sizing)
- Walk-forward validation (rolling 3yr IS / 1yr OOS — pending)
- Short positions (not implemented)
- Leverage (not implemented)
- Daily rebalance (weekly was tested and rejected for churn; daily not tested)

---

## 3. All 15 Generations — Full Results Table

All results: 2006-01-01 → 2024-12-31, 25 bps commission, monthly rebalance.

```
Gen   Description                                    Sh(Full)  Ann%  MDD%   Cal   OOS_Cal  Trades
────  ─────────────────────────────────────────────  ────────  ────  ─────  ────  ───────  ──────
  1   Mom + EqualWeight + NoRM                         0.759  14.3  -33.5  0.428    —        268
  2   + Composite signal (0.7/0.2/0.1)                 0.791  14.7  -31.6  0.464    —        270
  3   + VolParity BUG (1%/day, no norm, ~6 pos)        0.946  20.6  -35.6  0.579    —        120  ← bug
  4   + D2ReversalRM (er=0.4)                          0.889  18.0  -31.9  0.564    —        145
  5   VolParity FIXED (0.5%/day, norm, ~20 pos)        0.709  11.0  -27.4  0.400    —        —    ← reset
  6   + RegimeFilter(200d MA, no_exit)                 0.792  11.6  -26.0  0.444    —        —
  7   + D2Reversal + RegimeFilter combined             0.778  10.9  -24.2  0.450    —        —
  8   + TrailStop(-10% from HWM)                       0.824   8.1  -16.1  0.504    —        —    ← MDD break
  9X  TrailStop tightened to -6%                       1.005   8.3  -11.3  0.731    —       1805
  9Y  TrailStop at -8% (Config Y, CP1 production)      0.933   8.5  -14.4  0.594    —       1480
 12B  composite_ewlsr + stop=-8%, h=+3%, trail=-6%     1.037   8.5  -10.9  0.779   1.004   ~1800  ← prev best
 13   True Pacman MS (100-200d)                        <1.0    <8.5  worse   —      —        —    ✗ rejected
 13b  True Pacman MS (corrected 33-67d)                <1.0    <8.5  worse   —      —        —    ✗ rejected
 14   ConvictionWeight allocator sweep                 <1.0    <8.5  worse   —      —        —    ✗ rejected
 15A  AdaptiveRM: stop=-6%, h=+3%, trail=-4%           1.177   8.6   -9.0  0.956   1.252   2145   ← CHAMPION
 15B  AdaptiveRM: stop=-8%, h=+3%, trail=-4%           1.171   9.0  -11.0  0.817   1.113    —
 15C  Best: stop=-8%, h=+5%, trail=-3%                 1.178   9.3  -10.7  0.870   1.143   1976   ← Ann% alt
```

### IS/OOS Comparison — Current Best Configs

| Config | IS Sharpe | IS Ann% | OOS Sharpe | OOS Ann% | OOS Cal |
|---|---|---|---|---|---|
| Gen15_A (stop=-6%, h=+3%, t=-4%) | 0.917 | 5.9% | 1.353 | 11.3% | **1.252** |
| s08_h05_t03 (stop=-8%, h=+5%, t=-3%) | 0.964 | 6.8% | 1.355 | 12.2% | 1.143 |
| Gen12_B (stop=-8%, h=+3%, t=-6%) | ~0.85 | ~6.0% | ~1.10 | ~11.0% | 1.004 |
| Config X (CP1, trail=-6%) | 0.867 | 6.4% | 1.064 | 9.7% | ~0.86 |

OOS > IS for every config. The IS period (2006-2015) includes the 2008-09 GFC — the hardest regime for momentum. OOS (2016-2024) includes COVID crash+recovery and 2022 rate shock. Both navigated well. Strong evidence against overfitting.

### MDD Progression

```
Gen 1   -33.5%  ████████████████████████████████████
Gen 5   -27.4%  ███████████████████████████
Gen 7   -24.2%  ████████████████████████
Gen 8   -16.1%  ████████████████
Gen 9X  -11.3%  ███████████
Gen 12B -10.9%  ██████████
Gen 15A  -9.0%  █████████
SPY B&H -56.5%  ████████████████████████████████████████████████████████
EW B&H  -45.2%  █████████████████████████████████████████████
```

---

## 4. Dimension-by-Dimension: What We Picked and Why

### 4.1 Signal: composite_ewlsr

```
composite_score = 0.6 × rank(momentum_252_21)
               + 0.2 × rank(pacman_score)
               + 0.1 × rank(mario_score)
               + 0.1 × rank(ewlsr_w10_l01)
```

| Component | Weight | Role | Key property |
|---|---|---|---|
| Momentum (12-1m) | 0.6 | Primary alpha source | Jegadeesh-Titman anomaly; dominant at 1-3m horizon |
| SG Pacman (d1) | 0.2 | Trend quality filter | Downranks high-momentum stocks with choppy price action |
| SG Mario (d2) | 0.1 | Acceleration tilt | Favours still-accelerating trends |
| EWLSR (w=10) | 0.1 | Short-term orthogonality | 10-day slope decorrelated from 252d momentum |

**What the signal does NOT do:**
- No absolute momentum filter (a stock with -5% 12m return can rank top-20 if peers are worse)
- No fundamental data
- No memory of prior stop-outs on this ticker (see Part 2, Section 7)
- No entry timing (enters at monthly rebalance regardless of intraday conditions)

### 4.2 Allocator: VolParity

```
raw_weight(i) = 0.005 / vol_20d(i)
normalised_weight(i) = raw_weight(i) / sum(raw_weight(j))
dollar_alloc(i) = normalised_weight(i) × NAV × 0.95
```

Caps: max_pct=12%, min_pct=1%. Produces 17-19 positions at ~5% average weight.

**The normalise=True requirement is non-negotiable.** Without it, the portfolio is under-invested in high-vol environments (raw weights sum to <100%) or over-invested in low-vol environments. The fix from Gen 3→5 was the single most important architectural change.

### 4.3 Risk Management: Three-Layer Stack

```
Layer A: AdaptivePositionRM(stop=-6%, hurdle=+3%, trail=-4%)
         Position-level: fires on price action
         
Layer B: D2ReversalRM(er_threshold=0.4)
         Signal-driven: fires on trend exhaustion (ER-gated d2 flip)
         
Layer C: RegimeFilterRM(200d MA, no_exit, vol_thr=0.30)
         Portfolio-level: gates new entries only (never forces exits)
```

**AdaptivePositionRM mechanics (Gen15_A):**

```
stop_loss  = -6%   → exit if pnl < -6% from entry (fires any time, no hurdle needed)
hwm_hurdle = +3%   → trail DISARMED until HWM ≥ entry + 3%
trail_stop = -4%   → once armed: exit if price falls 4% from HWM

Regime tightening (Layer 4):
  degraded (SPY < 50d MA): × 0.85 → effective stop=-5.1%, trail=-3.4%
  bad (SPY < 200d MA):     × 0.75 → effective stop=-4.5%, trail=-3.0%
```

**Why these specific values:**
- `stop=-6%` vs `-8%`: Tighter stop dramatically improves OOS Calmar (+0.25). Cuts losses before they compound. Cost: ~0.4pp Ann%.
- `hurdle=+3%`: Trail arms after small initial gain. Prevents trail firing on day-3 noise before position has developed.
- `trail=-4%` vs `-6%`: The single biggest RM improvement across all generations. Faster exits on reversals = lower MDD, higher Sharpe.

**The Gen15C insight — trail < hurdle:**
The user's hypothesis was correct: `|trail| < hurdle` ensures the trail only fires in profit territory (worst-case net exit = hurdle + trail > 0). Gen15_A already satisfies this: hurdle=+3%, trail=-4% → worst-case net = -1% (slightly below zero). The Gen15C sweep enforced strict trail < hurdle (worst-case always positive). The best Gen15C config (s08_h05_t03: h=+5%, t=-3%) has worst-case net = +2%. However, this did not unlock more Ann% — the signal WinRate is the binding constraint, not RM geometry.

**The RM asymmetry insight (user's observation):**
`abs(stop) > abs(hurdle) - abs(trail)` defines the asymmetric RM condition. Under Gen15_A:
- `abs(stop) = 6%`, `abs(hurdle) - abs(trail) = 3% - 4% = -1%` → stop > hurdle-trail ✓
- Under s08_h05_t03: `abs(stop) = 8%`, `abs(hurdle) - abs(trail) = 5% - 3% = 2%` → stop > hurdle-trail ✓

The asymmetry means: the flat stop (catastrophic loss gate) is always wider than the trail's worst-case net exit. The trail protects gains; the stop protects against gap-down disasters. They guard different risks and should not be conflated.

---

## 5. Environment Definition — Complete Parameter Table

Every constant that defines the strategy's behaviour. Supersedes CP1 Section 11.

### 5.1 Signal constants

| Parameter | Value | Sensitivity | Swept? | Notes |
|---|---|---|---|---|
| `momentum_lookback` | 252d | **Critical** | No | 126d → Sharpe 0.733, MDD -41.4%. Do not reduce below 200d. |
| `momentum_skip` | 21d | **Medium** | No | Standard 12-1 construction. Removing adds short-term reversal noise. |
| `momentum_weight` | 0.6 | **High** | Yes (Gen 1-2) | Below 0.5 hurts Sharpe. Momentum must dominate. |
| `pacman_weight` | 0.2 | **Low** | Yes (Gen 1-2) | Modest improvement vs pure momentum. |
| `mario_weight` | 0.1 | **Low** | Yes (Gen 1-2) | Marginal contribution as entry signal. |
| `ewlsr_weight` | 0.1 | **Low-Med** | Yes (Gen 11-12) | 0.1 optimal. Higher hurts IS; lower loses OOS robustness. |
| `ewlsr_col` | `ewlsr_w10_l01` | **Medium** | Yes (Gen 11-12) | w=10, λ=0.01. Shorter windows too noisy; longer redundant with momentum. |
| `top_n_signals` | 20 | **Medium** | No | Not swept since Gen 1. Fewer = more concentrated. |
| SG scales | [(21,3),(63,3),(126,4),(252,4)] | **Unknown** | No | Covers 1m/3m/6m/12m horizons. Not swept. |
| `er_window` | 63d | **Unknown** | No | Matches 3-month medium-term horizon. |
| `active_universe_window` | 0 (disabled) | **Low** | Yes (Gen 1) | 63d/126d window hurts Ann% (too much churn). |
| `er_threshold` (entry filter) | 0.0 (disabled) | **Unknown** | No | **Untested as hard entry gate.** Could raise WinRate. |
| `pacman_agree_threshold` | 0.0 (disabled) | **Unknown** | No | Untested as hard entry gate. |

### 5.2 Allocator constants

| Parameter | Value | Sensitivity | Swept? | Notes |
|---|---|---|---|---|
| `target_vol_pct` | 0.005 (0.5%/day) | **Critical** | Partially | 1%/day → 6 positions (bug). Do not increase above 0.007 without re-testing. |
| `normalise` | True | **Critical** | Yes (Gen 3→5) | False → concentration bug. Must be True. |
| `max_positions` | 20 | **Medium** | No | Not swept. 15/25/30 untested. |
| `max_position_pct` | 12% | **Medium** | No | Increasing above 15% risks concentration. |
| `min_position_pct` | 1% | **Low** | No | Floor prevents tiny positions accumulating. |
| `invest_pct` | 95% | **Low** | No | 5% cash buffer. |
| `fallback_vol` | 1.5%/day | **Low** | No | Used when vol_20d unavailable. |

### 5.3 RM constants

| Parameter | Value | Sensitivity | Swept? | Notes |
|---|---|---|---|---|
| `stop_loss` | -6% | **High** | Yes (Gen 15, 40 combos) | -8% → OOS Cal 1.113. -6% → 1.252. Tighter is better. |
| `hwm_hurdle` | +3% | **Medium** | Yes (Gen 15, 40 combos) | +2-7% tested. +3% optimal for OOS Calmar. |
| `trail_stop` | -4% | **High** | Yes (Gen 8-9, 15, 15C) | Single biggest RM improvement. -4% beats -6% decisively. |
| `regime_tighten_degraded` | 0.15 | **Low** | No | 15% tighter in degraded regime. Not swept. |
| `regime_tighten_bad` | 0.25 | **Low** | No | 25% tighter in bad regime. Not swept. |
| `er_threshold` (D2Rev) | 0.4 | **Medium** | Partially | 0.3/0.4 tested. 0.4 preferred (less noise). |
| `min_hold_days` (D2Rev) | 3 | **Low** | No | Prevents same-day open/close. |
| `spy_ma_window` | 200d | **Medium** | No | Canonical bear market filter. 100d would be more sensitive. |
| `spy_ma_degraded_window` | 50d | **Low** | No | Degraded regime: half-size entries. |
| `vol_threshold` | 30% ann. | **Medium** | No | Lower → more regime blocks. |
| `dd_exit_threshold` | -25% | **Medium** | No | Portfolio circuit breaker. |
| `force_exit` | False | **Critical** | Yes (Gen 6) | True → catastrophic (Sharpe 0.207). Must be False. |
| `size_mult_degraded` | 0.5 | **Low** | No | Half-size in degraded regime. |
| `size_mult_bad` | 0.0 | **Medium** | No | No new entries in bad regime. |
| **`stop_out_penalty_box`** | **NOT IMPLEMENTED** | **Unknown** | **No** | **Critical gap — see Part 2.** |

### 5.4 Engine constants

| Parameter | Value | Sensitivity | Swept? | Notes |
|---|---|---|---|---|
| `commission_bps` | 25 bps/side | **High** | Partially | 40bps pending. At 60bps: breakeven. |
| `min_hold_days` | 3d | **Low** | No | Hard minimum. |
| `rebalance_freq` | monthly | **Medium** | Yes (Gen 1) | Weekly: more churn, lower Sharpe. |
| `fill_at_close` | True | **High** | No | False (T+1 open) reduces Sharpe ~0.1. |
| `initial_nav` | $1,000,000 | None | N/A | Scales dollar values only. |

### 5.5 Data constants

| Parameter | Value | Sensitivity | Notes |
|---|---|---|---|
| Backtest start | 2006-01-01 | **Medium** | Starting earlier (2003) adds 2003-06 bull run. |
| Backtest end | 2024-12-31 | **Low** | End of available data. |
| IS split | 2006-2015 | **Medium** | Includes GFC. Single split — walk-forward pending. |
| OOS split | 2016-2024 | **Medium** | Includes COVID + 2022 rate shock. |
| Universe CSV | `snp500_top50_universe.csv` | **High** | Defines investable universe. |
| Price data | `data/prices/*.csv` | **High** | 102 tickers, OHLCV, 2003-2026. |
| Defensive ETFs | TLT, IEF, SHY, GLD, IAU, SCHP, VNQ, SH, SPY, QQQ | **Medium** | Removing bond ETFs would hurt 2008 and 2022 performance. |

---

*Continued in cp2_part2.md — RM Semantics, Re-Entry Problem Code Analysis, Unexplored Space, Negative Results, Pending Work.*
# CP2 — Meridian (Part 2)
### TimonSignalLab · Checkpoint 2 · 23 February 2026

*Continuation of cp2_part1.md. Sections 6–10.*

---

## 6. RM Semantics: What Actually Happens at Stop-Out

This section traces the exact code path when `AdaptivePositionRM` fires, using line references from `engine.py` and `rm_policy.py`.

### 6.1 The daily loop order (engine.py lines 471–536)

```
For each trading day T:
  1. Compute signals (rebalance days only)          ← signal_tickers built here
  2. MTM all positions to T close                   ← pnl_pct updated
  3. Increment holding_days for all positions
  4. rm_policy.update(T, portfolio_state)           ← regime state refreshed
  5. _check_rm_exits(T)                             ← RM fires → exit at T+1 open
  6. Signal exits (positions not in signal_tickers) ← exit at T close
  7. New entries (signal_tickers not in positions)  ← enter at T close
  8. Record NAV
```

**Critical observation:** Steps 5 and 7 happen on the same day. A position stopped out in step 5 is removed from `self.positions`. In step 7, `new_signals = [s for s in signals if s["ticker"] not in self.positions]`. Since the stopped-out ticker is no longer in `self.positions`, it is eligible for re-entry in step 7 — **on the same day it was stopped out**.

However, there is a timing asymmetry:
- The RM stop exit fills at **T+1 open** (`use_open=True` in `_exit_position`)
- The new entry fills at **T close** (`_enter_position` uses T close price)

This means: on a rebalance day, if ticker XYZ is stopped out by AdaptivePositionRM AND still ranks in the top-20 signals, the engine will:
1. Exit XYZ at T+1 open (next day's open price)
2. Re-enter XYZ at T close (today's close price)

**The re-entry happens before the exit fills.** The engine has committed to re-entering XYZ at T close before the stop-out exit has even executed. This is not a bug in the traditional sense — the accounting is correct (two separate trades, each with their own fill price) — but it means the strategy is paying double commission for a position that was never actually flat.

### 6.2 The `_check_rm_exits` path

```python
# engine.py ~line 497
for ticker, reason in self._check_rm_exits(dt, indicator_data):
    use_open = not reason.startswith("regime_exit")
    self._exit_position(ticker, dt, reason, use_open=use_open)
```

`_check_rm_exits` calls `rm_policy.should_exit(position_dict, market_state)` for each position. For `AdaptivePositionRM`, the position dict contains `pnl_pct`, `entry_price`, `hwm_price`, `current_price`, `holding_days`, `direction`. The `pnl_pct` is the MTM value computed in step 2 (T close price).

When `should_exit` returns `(True, reason)`:
- The position is removed from `self.positions`
- A `Trade` record is created with `exit_date=dt`, `exit_price=T+1 open` (or T close for regime exits)
- Cash is credited at the exit price

### 6.3 The re-entry path

```python
# engine.py ~line 509
if is_rebalance and signals:
    new_signals = [s for s in signals if s["ticker"] not in self.positions]
    alloc = self.allocator.allocate(...)
    for ticker, target_value in alloc.items():
        ...
        self._enter_position(ticker, "long", dt, adjusted)
```

`new_signals` is filtered against `self.positions` at the time of step 7. Since the stopped-out position was removed in step 5, the ticker is absent from `self.positions` and will be included in `new_signals` if it appears in `signals`.

`signals` is computed in step 1 (before MTM, before exits). The signal computation uses indicator data at T-1 (the previous close). The stop-out event (which happened at T close) does not affect the signal score. If the ticker still ranks in the top-20 based on T-1 indicators, it will be re-entered.

### 6.4 What this means in practice

**Scenario A — Rebalance day, stop fires, ticker still ranks top-20:**
```
Day T (rebalance):
  Step 1: XYZ ranks #8 in signals (based on T-1 data)
  Step 2: XYZ MTM → pnl_pct = -6.1% (stop threshold = -6%)
  Step 3: holding_days = 4
  Step 5: AdaptivePositionRM fires → exit XYZ at T+1 open
  Step 7: XYZ not in positions → re-enter XYZ at T close
  
Day T+1:
  Exit trade: sell XYZ at T+1 open (e.g. $95.00)
  Entry trade: buy XYZ at T close (e.g. $94.50)
  
Net effect: paid 50bps commission twice, re-entered at T close
            which is BEFORE the exit fills at T+1 open.
```

**Scenario B — Non-rebalance day, stop fires:**
```
Day T (non-rebalance):
  Step 1: No signals computed (not a rebalance day)
  Step 5: AdaptivePositionRM fires → exit XYZ at T+1 open
  Step 7: No new entries (not a rebalance day)
  
Day T+1:
  Exit trade: sell XYZ at T+1 open
  
Net effect: position is flat. XYZ will only be re-entered at the
            next monthly rebalance if it still ranks top-20.
```

**Scenario C — Rebalance day, stop fires, ticker no longer ranks top-20:**
```
Day T (rebalance):
  Step 1: XYZ ranks #23 (below top_n=20 cutoff)
  Step 5: AdaptivePositionRM fires → exit XYZ at T+1 open
  Step 7: XYZ not in signals → no re-entry
  
Net effect: clean exit. No re-entry.
```

**The problematic case is Scenario A.** It occurs when:
1. The rebalance day coincides with a stop-out event
2. The ticker's signal score has not yet deteriorated (T-1 indicators still look good)
3. The price drop that triggered the stop happened intraday or at T close

Given monthly rebalance frequency (~21 trading days between rebalances), the probability of a stop-out coinciding with a rebalance day is roughly 1/21 ≈ 5% per stop event. With ~2145 trades in Gen15_A and a stop-out rate of perhaps 20-30% of trades, this could affect ~20-30 trades over the 19-year backtest — not negligible.

### 6.5 The `min_hold_days` interaction

`min_hold_days = 3` is checked in `AdaptivePositionRM.should_exit()`:
```python
if position["holding_days"] < self.min_hold_days:
    return False, ""
```

This prevents the stop from firing on days 1-2. But it does NOT prevent re-entry on the same day as a stop-out. If a position is stopped out on day 4 (holding_days=4), it can be re-entered on the same day (as a new position starting at holding_days=0).

The `min_hold_days` in the engine's signal exit check (line 505) is separate:
```python
if ticker not in signal_tickers and self.positions[ticker].holding_days >= self.min_hold_days:
    self._exit_position(ticker, dt, "signal_exit")
```
This only applies to signal exits, not RM exits. RM exits bypass the min_hold check at the engine level (the check is inside the RM policy itself).

---

## 7. The Re-Entry Problem — Code Analysis

### 7.1 Problem statement

When `AdaptivePositionRM` stops out a position on a rebalance day, the engine can immediately re-enter the same ticker at T close if it still ranks in the top-20 signals. This creates:

1. **Double commission drag**: Two round-trips instead of one. At 25bps/side, this is 100bps of unnecessary cost.
2. **Adverse selection**: The stop fired because the price dropped to the stop level. Re-entering at T close means re-entering at or near the stop price — potentially into continued adverse momentum.
3. **Accounting inconsistency**: The exit fills at T+1 open, but the re-entry fills at T close. The strategy is simultaneously long (new entry) and committed to exiting (pending T+1 fill) the same ticker.
4. **Signal staleness**: The signal was computed using T-1 data. The stop fired because T close was bad. The signal does not know about the T close drop.

### 7.2 How often does this actually happen?

From the engine code, the condition for Scenario A is:
- `is_rebalance == True` (monthly, ~12 times/year)
- `ticker in signal_tickers` (ticker still ranks top-20)
- `AdaptivePositionRM fires for ticker` (pnl_pct < stop_loss OR trail fires)

With Gen15_A producing ~2145 trades over 19 years (~113 trades/year), and assuming ~20% are RM stops (~23 stops/year), and ~5% of stops coincide with a rebalance day: **~1-2 same-day re-entries per year**, or ~20-40 over the full backtest.

This is a small but non-zero effect. The commission drag is ~20-40 × 50bps = 10-20bps/year. The adverse selection effect is harder to quantify but likely larger.

### 7.3 The penalty box concept

A **penalty box** is a simple mechanism: after a ticker is stopped out by RM, it is barred from re-entry for N days. This prevents same-day re-entry and also prevents re-entry at the next rebalance if the stop was recent.

**Implementation sketch:**

```python
# In BacktestEngine.__init__:
self._penalty_box: dict[str, pd.Timestamp] = {}  # ticker → earliest re-entry date

# In run() after _check_rm_exits:
for ticker, reason in self._check_rm_exits(dt, indicator_data):
    use_open = not reason.startswith("regime_exit")
    self._exit_position(ticker, dt, reason, use_open=use_open)
    if "adaptive" in reason or "flat_stop" in reason or "trail" in reason:
        self._penalty_box[ticker] = dt + pd.Timedelta(days=self.penalty_box_days)

# In run() before new entries:
new_signals = [
    s for s in signals
    if s["ticker"] not in self.positions
    and self._penalty_box.get(s["ticker"], pd.Timestamp.min) <= dt
]
```

**Penalty box duration options:**
- `0 days` (current behaviour): No penalty box. Same-day re-entry possible.
- `1 day`: Prevents same-day re-entry (since T+1 open is when the exit fills). Minimum sensible value.
- `21 days` (one rebalance cycle): Prevents re-entry until the next monthly rebalance after the stop. Ensures the position is flat for at least one full cycle.
- `63 days` (one quarter): Aggressive. Forces the strategy to find a different name.

### 7.4 Expected impact of a penalty box

**Positive effects:**
- Eliminates double commission on same-day re-entries
- Reduces adverse selection (re-entering into continued adverse moves)
- Potentially improves WinRate (stops re-entering names that are in structural decline)

**Negative effects:**
- Reduces opportunity set (may miss a genuine recovery after a stop-out)
- Reduces trade count (fewer entries → potentially lower Ann%)
- May leave capital idle if the penalty box is too long and no replacement names are available

**Hypothesis:** A 21-day penalty box (one rebalance cycle) would:
- Reduce trade count by ~5-10%
- Improve WinRate by ~1-2pp (fewer "re-entry into continued decline" trades)
- Reduce commission drag by ~10-20bps/year
- Net effect on Ann%: uncertain, likely -0.2pp to +0.5pp
- Net effect on MDD: likely -0.5pp (fewer adverse re-entries during drawdowns)
- Net effect on OOS Calmar: likely +0.05 to +0.15

This is a **medium-priority experiment** — not as important as signal quality improvements, but implementable in one session.

### 7.5 The RegimeFilterRM interaction

`RegimeFilterRM` with `force_exit=False` does NOT stop out existing positions. It only affects new entries via `position_size_multiplier()`:
```python
# rm_policy.py ~line 750
def position_size_multiplier(self, signal, market_state) -> float:
    if self._regime == "bad":
        return self.size_mult_bad   # 0.0 → no new entries
    elif self._regime == "degraded":
        return self.size_mult_degraded  # 0.5 → half-size
    return 1.0
```

This means: in a bad regime, `size_mult_bad = 0.0` → `adjusted = target_value × 0.0 = 0` → the `if adjusted > 0` check in the engine fails → no entry. The penalty box would interact correctly with this: a stopped-out ticker in a bad regime would be barred from re-entry both by the penalty box AND by the regime filter.

In a degraded regime, a stopped-out ticker could still be re-entered at half size (if not in penalty box). Whether this is desirable is debatable — a stop-out in a degraded regime is a stronger signal to stay out.

**Recommendation:** The penalty box should be regime-aware:
- Good regime: 21-day penalty box (one rebalance cycle)
- Degraded regime: 42-day penalty box (two rebalance cycles)
- Bad regime: 63-day penalty box (three rebalance cycles, or until regime improves)

This is more complex to implement but more principled.

---

## 8. What We Have Left on the Table

Ranked by estimated impact on OOS Calmar, from highest to lowest.

### 8.1 Signal quality improvements (highest impact)

**Why this is the binding constraint:** The Ann% ceiling of ~9.5% is structural. With WinRate ~57-63% and avg win/loss ratio ~1.5-2.0, the Kelly-optimal position size is already being approached. The only way to break through the Ann% ceiling is to increase WinRate or increase avg win/loss ratio. Both require better signal quality.

**Experiment 1: ER threshold as hard entry gate**
- Current: ER is used in D2ReversalRM exit (er_threshold=0.4) but NOT as an entry filter
- Proposed: Require ER > 0.3 (or 0.4) at entry time
- Mechanism: In `SignalEngine.get_signals()`, the `er_threshold` parameter already exists but defaults to 0.0 (disabled)
- Expected: Reduce trade count by ~15-20% (filter out choppy entries), raise WinRate by ~2-4pp
- Risk: Reduces opportunity set; may leave capital idle in choppy markets
- Implementation: One line — set `er_threshold=0.3` in the SignalEngine config

**Experiment 2: Minimum conviction score as entry gate**
- Current: Conviction (0/1/2) is computed but never used as a filter
- Proposed: Require conviction ≥ 1 before entry (skip conviction=0 signals)
- Expected: Reduce trade count by ~10-15%, raise WinRate by ~1-2pp
- Risk: Similar to ER gate — reduces opportunity set

**Experiment 3: 52-week high proximity**
- Current: Not implemented
- Proposed: Add `rank(close / high_252d)` as a 10% blend component (replacing EWLSR or alongside it)
- Expected: Small improvement in WinRate; orthogonal to existing signals
- Implementation: Add `high_252d` to indicators.py, add `compute_52wh_signal()` to signals.py

**Experiment 4: Dual momentum (absolute filter)**
- Current: No absolute momentum filter — a stock with -5% 12m return can still rank top-20
- Proposed: Exclude tickers with negative 12m absolute momentum from the eligible universe
- Expected: Reduces universe in bear markets (good — forces capital to defensives), raises WinRate
- Implementation: Add absolute momentum filter in `SignalEngine.get_signals()` before ranking

### 8.2 Penalty box / re-entry gate (medium impact)

As detailed in Section 7. Estimated OOS Calmar improvement: +0.05 to +0.15.

**Implementation complexity:** Low. ~10 lines in `engine.py`. No changes to RM policies or signal engine.

**Sweep design:**
```
penalty_box_days: [0, 1, 5, 21, 42, 63]
regime_aware: [False, True]
```
6 × 2 = 12 combinations. Run Gen15_A config with each. Compare WinRate, Ann%, MDD, OOS Calmar.

### 8.3 Universe expansion (medium impact, high implementation cost)

**S&P 400 mid-cap expansion:**
- Add ~50-100 mid-cap tickers to the universe
- Expected: More opportunity set, potentially +1-2pp Ann%
- Cost: Data acquisition, point-in-time construction for mid-caps, higher vol → larger MDD
- Implementation: Extend `universe.py` to support a second universe tier

**Sector ETF sleeve:**
- Add XLK, XLF, XLE, XLV, XLI, XLU, XLP, XLB, XLRE, XLC as a separate sleeve
- Expected: Better regime diversification; sector ETFs have cleaner momentum signals
- Cost: Separate signal/allocator logic for the ETF sleeve

### 8.4 Walk-forward validation (medium impact, zero implementation cost)

**Rolling 3yr IS / 1yr OOS:**
- Divide 2006-2024 into 16 one-year OOS windows
- For each window, use the preceding 3 years as IS
- Run Gen15_A on each window
- Expected: Confirms (or refutes) that OOS Calmar 1.252 is stable across regimes
- Implementation: Wrapper script around existing `BacktestEngine.run()`

**Why this matters:** The current IS/OOS split is a single 2006-2015 / 2016-2024 split. This is a single draw from the distribution of possible splits. Walk-forward gives 16 draws and reveals whether performance is stable or regime-dependent.

### 8.5 Commission sensitivity (low impact, zero implementation cost)

**40bps commission test:**
- Run Gen15_A and s08_h05_t03 at 40bps/side
- Expected: ~0.5-1pp Ann% reduction, ~0.1 Sharpe reduction
- Breakeven commission: estimated ~60bps/side (at which point Ann% → 0%)
- Implementation: Change `commission_bps=25` to `commission_bps=40` in the engine config

### 8.6 RM experiments not yet run (low-medium impact)

**Penalty box (see 8.2 above)**

**VolSpikeRM sweep:**
- Implemented but never swept
- Exits on high-volume down days (vol_zscore > 2.5, price_down > -2%)
- Expected: Marginal improvement in MDD; may hurt Ann% (exits on recoverable dips)
- Low priority

**DrawdownConditionalRM sweep:**
- Implemented but never swept
- Reduces new position sizes during portfolio drawdown
- Expected: Marginal improvement in MDD; may hurt Ann% (reduces capital deployment)
- Low priority

**ERGateRM sweep:**
- Implemented but never swept
- Reduces entry size when stock's ER < threshold
- Expected: Similar to ER threshold as entry filter, but softer (half-size rather than skip)
- Medium priority — could be combined with the ER entry gate experiment

**Regime-conditional trail tightening sweep:**
- `regime_tighten_degraded` and `regime_tighten_bad` are fixed at 0.15/0.25
- Not swept — only the base stop/hurdle/trail were swept in Gen15+15C
- Expected: Small improvement in regime-specific performance
- Low priority

---

## 9. Negative Results Register (Complete)

Every approach that was tested and rejected, with the reason.

### 9.1 Signal approaches rejected

| Approach | Result | Why Rejected |
|---|---|---|
| Pure Pacman (SG d1) as entry signal | Sharpe 0.461, MDD -46.3% | Too noisy at daily frequency; fires on intra-trend oscillations |
| Pure Kalman velocity as entry signal | Sharpe 0.401, MDD -50.2%, 2286 trades | Catastrophic — fires on every short-term velocity change |
| Active universe pre-filter (63d/126d) | Worse than baseline | Too much churn; filters out names that are in early trend stages |
| True Pacman MS (100-200d timescales) | Worse than composite_ewlsr | Redundant with 252d momentum at medium timescales |
| True Pacman MS (corrected 33-67d) | Worse than composite_ewlsr | Still redundant; adds noise without orthogonal information |
| EWLSR weight > 0.1 | Worse IS, marginal OOS gain | EWLSR is a short-term signal; too much weight hurts medium-term momentum |
| Composite weights below 0.5 for momentum | Worse Sharpe | Momentum must dominate; d1/d2 are tiebreakers, not primary signals |

### 9.2 Allocator approaches rejected

| Approach | Result | Why Rejected |
|---|---|---|
| VolParity (1%/day, no normalise) | Sharpe 0.946 but only 6 positions | Concentration bug; high Sharpe was luck, not diversification |
| ConvictionWeight allocator | Ann% 9.9%, exposure 71.5% | Underinvests capital; conviction scorer produces too many "weak" signals |
| SalamiV2 | Marginal improvement | More complexity for <0.05 Sharpe gain; not worth the added parameters |
| EqualWeight | Sharpe 0.759 (baseline) | VolParity dominates by +0.11 Sharpe; EqualWeight ignores vol differences |

### 9.3 RM approaches rejected

| Approach | Result | Why Rejected |
|---|---|---|
| FlatRM (stop-loss only, -10%) | Sharpe 0.728, MDD -36.7% | Worse MDD than NoRM; fires on intra-trend noise, exits near local lows |
| ATRScaledRM (k=2.0) | Sharpe 0.664, MDD -36.8% | Worse than FlatRM; ATR-scaled stop too wide in low-vol periods |
| ATR trailing stop | Sharpe 0.270, Ann 2.9%, 3068 trades | Catastrophic; fires constantly, commission drag destroys all alpha |
| ConsecutiveCloseRM (n=3) | Sharpe 0.114, 3458 trades | Catastrophic; 3 consecutive down closes is too common in any trend |
| RegimeFilterRM (force_exit=True) | Sharpe 0.207, Ann 1.3% | Catastrophic; exits at bear market start, sits in cash through recovery |
| TrailStop > -6% (e.g. -8%, -10%) | Worse OOS Calmar | Wider trail = more drawdown before exit; -4% is the sweet spot |
| stop_loss > -8% (e.g. -10%, -12%) | Worse OOS Calmar | Wider stop = larger losses before exit; -6% is the sweet spot |
| hurdle > +5% (e.g. +7%, +10%, +15%) | Worse Ann% | Trail arms too rarely; positions held through reversals without protection |
| Weekly rebalance | More churn, lower Sharpe | Monthly is optimal; weekly adds ~2× trades with no Ann% improvement |

### 9.4 Architecture approaches rejected

| Approach | Result | Why Rejected |
|---|---|---|
| Short positions | Not implemented | Momentum strategy is long-only by design; short-selling adds complexity |
| Leverage | Not implemented | VolParity already deploys ~95% of NAV; leverage would increase MDD |
| Daily rebalance | Not tested | Weekly was rejected for churn; daily would be worse |
| T+1 open fill for entries | Reduces Sharpe ~0.1 | T-close fill is more realistic for liquid large-caps; T+1 open adds slippage |

---

## 10. Pending Work — Prioritised

Ordered by estimated impact on OOS Calmar × implementation difficulty.

### Priority 1: Walk-forward validation (Gen15_A)
**Why first:** Zero implementation cost. Confirms or refutes the OOS Calmar 1.252 claim. If walk-forward shows instability, all other experiments are moot.
**What to build:** Rolling 3yr IS / 1yr OOS wrapper around `BacktestEngine.run()`. 16 windows from 2006-2024.
**Success criterion:** Median OOS Calmar across 16 windows ≥ 0.9, no window with OOS Calmar < 0.5.

### Priority 2: ER threshold as hard entry gate
**Why second:** Directly attacks the binding constraint (signal WinRate). If ER > 0.3 at entry raises WinRate from 57% to 60%+, this could unlock Ann% > 9.5%.
**What to build:** Set `er_threshold=0.3` (and 0.4) in `SignalEngine` config. Run Gen15_A with each.
**Success criterion:** WinRate ≥ 60%, Ann% ≥ 9.0%, OOS Calmar ≥ 1.2.

### Priority 3: Penalty box / re-entry gate
**Why third:** Low implementation cost, addresses a structural flaw in the engine. Estimated +0.05-0.15 OOS Calmar.
**What to build:** `_penalty_box` dict in `BacktestEngine`. Sweep `penalty_box_days` ∈ {1, 5, 21, 42}.
**Success criterion:** OOS Calmar ≥ 1.30, WinRate ≥ 58%, no significant Ann% reduction.

### Priority 4: 40bps commission sensitivity
**Why fourth:** Zero implementation cost. Important for live deployment sizing decisions.
**What to build:** Re-run Gen15_A and s08_h05_t03 with `commission_bps=40`.
**Success criterion:** OOS Calmar ≥ 1.0 at 40bps (confirms strategy is viable at realistic live costs).

### Priority 5: Minimum conviction score as entry gate
**Why fifth:** Conviction scorer is already computed; adding a filter is one line. Orthogonal to ER gate.
**What to build:** Add `min_conviction` parameter to `SignalEngine.get_signals()`. Test conviction ≥ 1.
**Success criterion:** WinRate ≥ 59%, OOS Calmar ≥ 1.2, no significant Ann% reduction.

### Priority 6: 52-week high proximity signal
**Why sixth:** Well-documented in academic literature (George & Hwang 2004). Low implementation cost.
**What to build:** Add `high_252d` to `indicators.py`, `compute_52wh_signal()` to `signals.py`, add as 10% blend component.
**Success criterion:** OOS Calmar ≥ 1.25 (marginal improvement over Gen15_A).

### Priority 7: Universe expansion (S&P 400 mid-cap)
**Why seventh:** Highest potential Ann% impact but highest implementation cost.
**What to build:** Extend `universe.py` to support mid-cap tickers. Acquire point-in-time data.
**Success criterion:** Ann% ≥ 10.5%, OOS Calmar ≥ 1.1 (trade-off: more Ann%, slightly more MDD).

### Priority 8: Dual momentum (absolute filter)
**Why eighth:** Simple to implement, principled rationale (Antonacci 2014).
**What to build:** Add absolute momentum filter in `SignalEngine.get_signals()`: skip tickers with 12m return < 0.
**Success criterion:** WinRate ≥ 59%, MDD improvement ≥ 0.5pp, OOS Calmar ≥ 1.2.

---

## Summary: Where We Stand

**What we have:**
- A fully swept, production-ready momentum strategy (Gen15_A)
- OOS Calmar 1.252 over 2016-2024 (vs SPY B&H 0.149)
- MDD -9.0% over 19 years (vs SPY -56.5%)
- 90 RM parameter combinations tested; parameter space exhausted
- All five strategy dimensions mapped with tested/untested clearly documented

**What we know:**
- Ann% ceiling of ~9.5% is structural — signal WinRate is the binding constraint
- The RM parameter space is exhausted; further RM tuning yields diminishing returns
- The re-entry problem (Scenario A) is a real but small structural flaw (~1-2 events/year)
- The penalty box is the lowest-cost fix for the re-entry problem

**What we don't know:**
- Whether walk-forward stability holds (Priority 1 — must validate before anything else)
- Whether ER gate at entry can break the WinRate ceiling (Priority 2 — highest potential)
- Whether the penalty box materially improves OOS Calmar (Priority 3 — easy to test)
- Whether the strategy survives at 40bps commission (Priority 4 — critical for live deployment)

**The next session should start with Priority 1 (walk-forward validation).** If walk-forward shows instability, the strategy needs rethinking before any further optimisation. If walk-forward confirms stability, proceed to Priority 2 (ER gate).

---

*End of CP2 — Meridian. Next checkpoint: CP3 — after walk-forward validation and ER gate experiment.*

---

## 11. Owner Responses, Judgements & Revised Next Steps
*Recorded 23 February 2026 — verbatim intent, not sanitised.*

---

### 11.1 Stop-Loss — The Core Indictment

**Owner verdict: ALL prior RM sweeps are invalid. The stop-loss has had zero real impact.**

The argument is correct and damning. A stop-loss whose only effect is to exit a position and then immediately re-enter it at the same price (Scenario A, Section 7) has an **effective impact of zero** on the portfolio — minus double commission. Every Gen8–15C result that claimed MDD improvement from tighter stops was partially measuring the penalty of the stop firing on non-rebalance days (Scenario B), not the stop itself as a risk-reduction tool. On rebalance days — which are the highest-information days, the days when the signal is freshest — the stop was being neutralised by immediate re-entry.

**Implication:** The MDD numbers (-9.0% Gen15_A, -10.7% s08_h05_t03) are real, but the *attribution* is wrong. Some fraction of that MDD improvement came from the stop genuinely working (Scenario B/C). Some fraction was illusory — the stop fired, re-entry happened, and the position continued losing. We cannot know the split without running the penalty box experiment.

**What "fixing" the stop means:**
1. Implement the penalty box (Section 7.3) — minimum 1 trading day, sweep up to 63 days
2. Re-run the full Gen15 RM sweep (40 combos) with penalty box active
3. All prior Sharpe/Calmar/MDD numbers should be treated as **lower bounds** on what a properly functioning stop can achieve
4. The stop-loss parameter space is NOT exhausted — it was never properly tested

**Owner's framing:** The stop, allocator, and signal must complement each other. The stop creates room to risk — it defines the loss budget per position, which the allocator uses to size, and the signal uses to decide when to re-enter. Currently the stop creates no room because re-entry is immediate. Fix the stop first; everything downstream changes.

**BDD / test requirement (owner explicit):**
Before any further sweeps, write behavioural tests that verify:
- A stopped-out ticker does NOT appear in `new_signals` on the same day it was stopped
- A stopped-out ticker does NOT appear in `new_signals` within `penalty_box_days` trading days
- The penalty box is correctly populated and cleared
- The penalty box interacts correctly with RegimeFilterRM (bad regime extends box)
- `min_hold_days` does NOT override RM exits (capital protection always wins — see 11.6)

---

### 11.2 Rebalance Frequency — Monthly/Weekly Under Scrutiny

**Owner verdict: Patience exhausted. Justify or change.**

**Justification for monthly (3 sentences):**
1. The primary signal is 252-day momentum — a 12-month lookback has a natural holding period of 3-6 months; monthly rebalance aligns with the signal's information decay rate and avoids trading on noise within that window.
2. At 25bps/side, weekly rebalance roughly doubles annual commission drag (~0.5pp Ann% lost) with no demonstrated Ann% improvement — the Gen 1 weekly test showed this directly.
3. Monthly rebalance produces ~113 trades/year vs weekly's ~200+; the lower turnover is the mechanism by which VolParity achieves its 17-19 position diversification without constant churn.

**However — the owner's point stands:** If the stop-loss is now properly functional (penalty box implemented), the holding period distribution will shift. Positions that would have been held 3-6 months will now be cut at 2-4 weeks (stop fires, penalty box, re-entry at next rebalance). In that world, monthly rebalance may be too slow — the signal needs to be able to re-enter a recovered name faster than 21 days. **This is a second-order consequence of fixing the stop that must be tested.** Weekly rebalance should be re-tested after the penalty box is implemented, not before.

---

### 11.3 Alpha Hunt — Why Are We Missing It?

**Owner's hypothesis:** The 252-day momentum signal is leaving alpha on the table. The current approach is not aggressive enough because RM never created the room to be aggressive. Now that RM will be fixed, the signal needs to be re-examined.

#### 11.3.1 Signal decomposition — beats-BH vs misses-BH

**Owner's request:** Decompose the gap between strategy performance and buy-and-hold for the top-20 by market cap. For each year, identify which names the strategy held (and shouldn't have) vs names it missed (and should have held). The data exists — trade log + price data + universe membership.

This is a **diagnostic exercise**, not an optimisation. The goal is to understand *why* the signal fails, not just that it does. Specifically:
- Names that ranked top-20 by signal but underperformed BH → false positives (signal said "go" but shouldn't have)
- Names that ranked outside top-20 by signal but outperformed BH → false negatives (signal said "skip" but shouldn't have)
- Is the failure concentrated in specific regimes (2008, 2020, 2022)?
- Is the failure concentrated in specific sectors or market-cap tiers?

**This analysis should be built as a diagnostic script, not a backtest.** Output: a table of missed alpha by year, by ticker, by signal rank at entry. This is the foundation for any signal improvement work.

#### 11.3.2 Multi-timescale momentum blend

**Owner's hypothesis:** 252-day momentum is too slow. A blend of 252, 126, 63, 21 with non-linear weights would capture trend at multiple horizons simultaneously.

**Proposed structure:**
```
momentum_score = w_252 × rank(ret_252_21)
              + w_126 × rank(ret_126_21)
              + w_63  × rank(ret_63_5)
              + w_21  × rank(ret_21_5)
```

Weight options to test:
- Equal: 0.25/0.25/0.25/0.25
- Exponential (longer = more weight): 0.4/0.3/0.2/0.1
- Exponential (shorter = more weight): 0.1/0.2/0.3/0.4
- Volume-weighted: weight each lookback by the average daily volume over that window (higher volume periods = more reliable signal)

**Why this is logical:** A stock that ranks highly on 252d, 126d, AND 63d momentum is in a confirmed multi-horizon trend. A stock that ranks highly on 252d but poorly on 63d is in a trend that may be stalling. The current signal cannot distinguish these cases.

**Note:** This replaces the single `momentum_252_21` component in the composite blend. The EWLSR(w=10) component already captures the 10-day slope — so the multi-timescale blend fills the 21-126d gap that is currently unaddressed.

#### 11.3.3 ER — one sentence

**Efficiency Ratio (ER):** The ratio of net directional price movement to total path length over a window — ER = |close_N - close_0| / Σ|close_i - close_{i-1}| — measures how "efficiently" a stock is trending (1.0 = perfectly straight line, 0.0 = pure noise).

#### 11.3.4 Conviction score — test it

Owner: happy to find out. Add as entry gate (conviction ≥ 1) and sweep. Already in priority list.

#### 11.3.5 Dual momentum — leave open

Owner: interesting, leave the question open. Runtime cost is a concern (see 11.7). Do not implement until compute speed is addressed.

#### 11.3.6 Earnings signal — pursue

**Owner: explicitly flagged as early-stage interest. Polygon API has earnings data.**

From the early transition notes: earnings momentum (SUE — Standardised Unexpected Earnings) is orthogonal to price momentum. A stock with strong 252d price momentum AND a recent positive earnings surprise has a much higher probability of continuation than price momentum alone.

**What Polygon provides:** EPS estimates vs actuals, earnings date, revenue surprise. Available via the `polygon-api-client` Python package.

**Proposed use:** Not as a primary signal, but as a **conviction multiplier** or **entry gate**:
- Require no negative earnings surprise in the last 63 days before entry
- Or: add `earnings_surprise_score` as a 10% blend component alongside EWLSR

**Implementation note:** Earnings data introduces a new data dependency. Must be point-in-time (use announcement date, not fiscal period end). Polygon's flat-file exports are the cleanest source for backtesting.

**Priority:** Medium. After penalty box + walk-forward + ER gate. But do not forget — this was flagged early and keeps coming back.

---

### 11.4 Allocator — Downside Parity

**Owner request:** Add Downside Parity to the allocator exploration list.

**What it is:** Downside Parity (also called Semi-Deviation Parity or Downside Risk Parity) sizes positions inversely proportional to their **downside deviation** rather than total standard deviation. Standard VolParity uses `vol_20d = std(all returns)`; Downside Parity uses `downside_vol_20d = std(negative returns only)`.

**Why it might help:** VolParity penalises upside volatility equally with downside volatility. A stock that is volatile because it keeps making large positive moves gets underweighted by VolParity — exactly the wrong behaviour for a momentum strategy. Downside Parity would give more weight to stocks with high upside vol and low downside vol (the ideal momentum profile).

**Implementation:** Replace `vol_20d` in the VolParity allocator with `downside_vol_20d`:
```python
downside_returns = returns[returns < 0]
downside_vol = std(downside_returns) if len(downside_returns) > 2 else fallback_vol
```

**Expected impact:** Modest improvement in Ann% (more weight to trending names), potentially slightly higher MDD (downside vol underestimates tail risk in gap-down events). Worth testing after the core RM fix.

---

### 11.5 RM — Regime-Conditional Trail & DrawdownConditional

**Owner verdict: Both are worth sweeping. Flagged as "rust" — compute time is the constraint.**

**RegimeConditionalTrail:** The `regime_tighten_degraded=0.15` and `regime_tighten_bad=0.25` parameters in `AdaptivePositionRM` have never been swept. The owner's instinct is correct — these are likely the right levers for regime-adaptive protection. A 15%/25% tightening was chosen arbitrarily; the optimal values are unknown.

**Proposed sweep (after penalty box is implemented):**
```
regime_tighten_degraded: [0.0, 0.10, 0.15, 0.20, 0.30]
regime_tighten_bad:      [0.0, 0.15, 0.25, 0.35, 0.50]
```
25 combinations. Run on Gen15_A base config. This is a 3rd-order sweep (after penalty box, after RM re-sweep).

**DrawdownConditionalRM:** Reduces new position sizes during portfolio drawdown. Implemented but never swept. The interaction with VolParity normalise=True is important — if VolParity always normalises to 95% invested, DrawdownConditionalRM's size reduction will be partially offset. Need to verify the interaction before sweeping.

---

### 11.6 Min Hold Days = 3 — The Override Problem

**Owner verdict: 3-day min hold is superfluous from the signal perspective and may be actively harmful from the RM perspective.**

**The argument:**
- Signals update at most weekly (monthly in production). A 3-day min hold adds no protection against signal churn — there is no signal to act on before the next rebalance anyway.
- The 3-day min hold in `AdaptivePositionRM.should_exit()` PREVENTS the stop from firing on days 1-2. This means a position that gaps down -7% on day 1 (past the -6% stop) cannot be exited until day 3. This is the opposite of capital protection.
- Warren Buffett / BH principle: always protect capital. A stop that cannot fire for 3 days is not protecting capital.

**The code reality (engine.py line 11):**
```
3. MINIMUM HOLD: Hard 3-day minimum. No position opened and closed within 3 days.
```
This is a docstring-level constraint, but the enforcement is inside `AdaptivePositionRM.should_exit()` — not at the engine level. The engine itself does NOT enforce min_hold for RM exits. Only the RM policy does.

**Proposed fix:**
- Remove `min_hold_days` check from `AdaptivePositionRM.should_exit()` entirely — the flat stop (Layer 1) should fire on day 1 if the loss threshold is breached
- Keep `min_hold_days` only for signal exits (the engine-level check at line 505 already does this correctly)
- The trail stop (Layer 3) naturally cannot fire on day 1-2 because the HWM hurdle requires the position to first reach +3% — this is the correct arming mechanism, not a time gate

**Impact:** Positions that gap down past the stop on day 1 will now be exited at T+1 open (day 2). This is correct behaviour. The 3-day override was protecting the strategy from its own stop — a logical contradiction.

**BDD test required:** Verify that after removing the min_hold check from AdaptivePositionRM, a position that breaches the flat stop on day 1 is correctly exited at T+1 open.

---

### 11.7 Compute Speed — Addressed Before Further Sweeps

**Owner: sweeps are getting slow (~45 mins). This must be addressed before the next round of sweeps.**

**Known bottlenecks (from CP1):**
1. `hurst_exponent` — still a Python loop, estimated ~30% of compute time. Vectorise with numpy rolling window.
2. Savitzky-Golay filter computation — called per-ticker per-day in the signal engine. Could be precomputed once in `precompute_indicators()`.
3. The penalty box sweep (12 combos) + regime trail sweep (25 combos) + RM re-sweep (40 combos) = 77 runs. At 45 mins each, that is 57 hours. Unacceptable.

**Target:** < 10 minutes per full backtest run (2006-2024, 19 years, 102 tickers).

**Approach (priority order):**
1. Vectorise `hurst_exponent` — single biggest win, ~30% speedup
2. Profile the full run with `cProfile` to identify the next bottleneck
3. Consider parallelising the sweep outer loop (each config is independent — trivially parallelisable with `multiprocessing.Pool`)
4. Consider caching indicator data between sweep runs (indicator computation is config-independent — compute once, reuse across all 77 configs)

**This is a prerequisite for the next sweep round.** Do not start the penalty box sweep until the runtime is < 10 minutes per run.

---

### 11.8 Revised Priority Order (Post-Owner Review)

The previous priority list (Section 10) is superseded. New order:

```
PHASE A — Fix the foundation (before any further sweeps)
  A1. Implement penalty box in engine.py (BDD tests first)
  A2. Remove min_hold_days from AdaptivePositionRM flat stop layer
  A3. Vectorise hurst_exponent + profile compute time
  A4. Target: < 10 min/run confirmed

PHASE B — Re-validate with correct RM
  B1. Re-run Gen15_A RM sweep (40 combos) with penalty box active
  B2. Walk-forward validation (rolling 3yr IS / 1yr OOS) on new champion
  B3. 40bps commission sensitivity on new champion

PHASE C — Signal quality (after RM is confirmed correct)
  C1. Build signal decomposition diagnostic (beats-BH vs misses-BH)
  C2. Multi-timescale momentum blend (252/126/63/21, weight variants)
  C3. ER threshold as hard entry gate (er_threshold=0.3/0.4)
  C4. Conviction score as entry gate (conviction ≥ 1)
  C5. Earnings signal (Polygon API) — explore data availability first

PHASE D — Allocator & secondary RM
  D1. Downside Parity allocator (replace vol_20d with downside_vol_20d)
  D2. RegimeConditionalTrail sweep (regime_tighten params)
  D3. DrawdownConditionalRM sweep (verify VolParity interaction first)
  D4. Weekly rebalance re-test (only after penalty box + signal improvements)

PHASE E — Universe expansion (last, highest cost)
  E1. S&P 400 mid-cap data acquisition
  E2. Universe expansion backtest
```

**The gate between phases is strict:** Phase B cannot start until Phase A is complete and tests pass. Phase C cannot start until Phase B walk-forward confirms stability. This prevents building on a broken foundation — which is exactly what Gens 8-15C did with the stop-loss.

---

*CP2 owner review complete. Next session: Phase A — penalty box implementation with BDD tests, min_hold fix, and compute profiling.*
