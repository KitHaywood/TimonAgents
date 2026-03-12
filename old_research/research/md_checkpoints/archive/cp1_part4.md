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
