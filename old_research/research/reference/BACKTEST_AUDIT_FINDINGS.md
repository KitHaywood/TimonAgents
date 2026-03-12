# Backtest Audit Findings: Why Performance Collapsed

**Date**: 2025-02-21
**Context**: After fixing Mark-to-Market (MTM) bugs in `combined_analysis.py`, the reported strategy performance collapsed from ~200,000% total return (Sharpe 2.40) to approximately -56% total return (Sharpe -0.14). This document explains why.

---

## Executive Summary

The original backtest had a **critical PnL attribution bug** that systematically omitted losses on exit days. This bug compounded geometrically over 22 years, inflating returns by orders of magnitude. With correct accounting, the signal retains real alpha (Sharpe 0.52 at zero commission) but **commission drag at 25bps destroys the edge** given the strategy's high trade frequency (~2400 trades over 22 years).

Three additional bugs were found: inverted short-side risk management, a drawdown halt that masked true behavior, and a T+1 fill data leak.

---

## Bug 1: Exit-Day PnL Omission (CRITICAL)

### What Happened
The mark-to-market (MTM) calculation ran **after** position exits. When a position was exited (stop loss, trail stop, or signal exit), the position was deleted from the portfolio **before** that day's price change was captured in the equity curve.

### Example
- Day T-1: Hold 1000 shares of AAPL at $100
- Day T: AAPL drops to $96. Stop loss triggers.
- **Old code**: MTM runs after exit → AAPL already deleted → daily_pnl misses the -$4,000 loss → equity shows ~$100,000
- **Fixed code**: MTM runs before exit → daily_pnl captures -$4,000 → equity shows ~$96,000

### Why It Compounded So Dramatically
- Stop losses fire on **down days** → the omitted PnL was systematically negative
- 465 stop-loss exits over 22 years, each omitting ~2-4% of position value
- Each omission inflated the equity base → more capital deployed → more omitted losses → geometric explosion
- The trade records themselves captured correct entry-to-exit PnL, but the **equity curve** (which drives compounding) was wrong

### Fix Applied
```python
# Lines 552-562 of combined_analysis.py
# MTM now runs BEFORE exits/rebalancing
if i > warmup:
    prev_dt = all_dates[i - 1]
    for sym, pos in positions.items():
        if sym in self.data and dt in self.data[sym].index:
            if prev_dt in self.data[sym].index:
                prev_price = self.data[sym].loc[prev_dt, 'close']
                current_price = self.data[sym].loc[dt, 'close']
                daily_pnl += pos['shares'] * (current_price - prev_price)
```

### Verification
| Metric | Before Fix (Buggy) | After Fix (Correct) |
|--------|-------------------|-------------------|
| Total Return | ~200,000% | -56% |
| Sharpe Ratio | ~2.40 | -0.14 |
| Annualized Return | ~40%+ | -3.1% |

---

## Bug 2: Short-Side Risk Management Inverted

### What Happened
Stop loss, trailing stop, and high-water-mark (HWM) tracking were all computed assuming long positions, regardless of direction.

For a **short** position at entry $100:
- Price rises to $104 (4% loss for short): `ret_from_entry = +0.04` → stop check `+0.04 < -0.04` = FALSE → **loss not stopped**
- Price drops to $96 (4% gain for short): `ret_from_entry = -0.04` → stop check `-0.04 < -0.04` = TRUE → **winner gets stopped**

Three sub-bugs:
1. **Stop loss** triggered on winning shorts, not losing ones
2. **Trail stop** only activated on losing shorts (hurdle check was inverted)
3. **HWM** tracked the highest price (wrong for shorts — should track lowest)

### Impact
Long/Short mode showed -95% total return, mostly due to shorts bleeding money unchecked while winners were cut.

### Fix Applied
Direction-aware returns, HWM, and stop/trail checks in `combined_analysis.py` lines 578-605.

---

## Bug 3: Drawdown Halt Masking True Behavior

### What Happened
`max_drawdown_halt = 0.30` (30%) caused the strategy to halt all trading when drawdown exceeded 30%. Once halted, the equity curve flatlined for the remainder of the backtest, producing:
- Artificially low volatility (6.1% vs true ~14.5%)
- Artificially low beta (0.14 vs true ~0.63)
- Misleading Sharpe ratios

### Key Finding
The strategy's true max drawdown is **-43%** (at 0 commission) and **-67%** (at 25bps commission), both exceeding the 30% halt. The halt was stopping the strategy during recoverable drawdowns.

### Impact on Diagnosis
When first testing the MTM fix with the halt active, the low volatility and beta made it appear the strategy was barely participating in the market. Disabling the halt (setting to 99%) revealed the true signal quality.

---

## Bug 4: Same-Bar Signal-and-Fill (Data Leak)

### What Happened
Signals were computed using Day T's closing price, and trades were executed at Day T's closing price. In reality, you cannot observe the close, compute cross-sectional rankings across 10 symbols, and execute trades all at the same instant.

### Impact
Moderate. Testing shows T+1 fill (signal on T, execute on T+1) has minimal impact on results:
- Same-bar: Sharpe 0.21
- T+1 fill: Sharpe 0.20

### Fix Applied
Added `fill_delay` parameter to `run_backtest()`. When `fill_delay=1`, signals computed on day T are stored and executed on day T+1.

---

## The Real Problem: Commission vs Trade Frequency

With all bugs fixed, the signal shows **genuine alpha**:

| Commission | Ann Return | Sharpe | Max DD | Trades |
|-----------|-----------|--------|--------|--------|
| 0 bps | +6.8% | 0.52 | -43.0% | 2408 |
| 10 bps | +2.7% | 0.26 | -50.5% | 2408 |
| 25 bps | -3.1% | -0.14 | -67.4% | 2408 |

**Commission at 25bps eats ~10% per year of alpha.** With 2408 trades over 22 years on a $100k account, total commission is approximately $150k — more than the entire starting capital.

### Commission Arithmetic
- 2408 trades × average position ~$20k × 25bps = ~$120k in commission
- Annualized: ~$5.5k/year on a $100k base = ~5.5%/year drag
- Signal alpha: ~6.8%/year (at 0 commission)
- Net: ~1.3%/year — barely positive, and the compounding of losses during drawdowns pushes it negative

---

## Backtesting Shortcomings Not Previously Recognized

### 1. Equity Curve vs Trade Records Divergence
The old backtest showed correct trade-level PnL in the trade log but incorrect portfolio-level PnL in the equity curve. **Lesson**: Always reconcile trade-level returns with portfolio equity changes.

### 2. No Commission Sensitivity Analysis
The explainer reported results at 25bps without testing sensitivity. A simple 0/10/25bps sweep would have revealed the commission dependence immediately. **Lesson**: Always test at multiple commission levels, including zero.

### 3. Drawdown Halt Hiding Signal Quality
The 30% drawdown halt made the strategy appear to have low volatility and low market correlation, masking the true risk profile. **Lesson**: Report metrics both with and without risk circuit-breakers.

### 4. Short-Side RM Never Validated
The long/short mode was tested but the RM logic was never verified for short positions. A single traced example would have caught the inversion. **Lesson**: Unit-test RM logic for both directions separately.

### 5. No Gross-of-Commission Reporting
The old backtest only reported net returns. Reporting gross returns alongside net would have immediately shown the commission drag. **Lesson**: Always report both gross and net performance.

### 6. Geometric Compounding of Small Biases
A per-exit PnL omission of ~2-4% of position value seems small. But over 465 stop-loss exits across 22 years, the geometric compounding turned this into a 200,000% inflation. **Lesson**: Even tiny per-trade biases compound catastrophically over long backtests.

---

## Current Best Configuration (Post-Fix)

After parameter sweep with corrected backtest (25bps commission, Long-Only):

| Config | Ann Return | Sharpe | Max DD | Trades |
|--------|-----------|--------|--------|--------|
| SV2 SL=-25% ExStab=10 | +2.2% | 0.21 | -42.2% | 4046 |
| SV2 SL=-25% ExStab=10 T+1 | +1.9% | 0.20 | -52.9% | 4050 |
| EW ExStab=7 T+1 | +1.4% | 0.17 | -67.9% | 1535 |
| SV2 SL=-25% ExStab=7 | +1.6% | 0.18 | -47.0% | 4077 |

Key tuning levers that helped:
- **Very wide stop loss (-25%)**: Essentially disabling RM stops, letting signal exits drive everything
- **High exit hysteresis (7-10 days)**: Requiring positions to be out of target set for 7-10 consecutive days before exiting, dramatically reducing churn
- **Salami V2 allocation**: "Never trim winners" approach reduces unnecessary rebalancing

---

## Path Forward: Options for Improvement

### Option A: Reduce Commission
If commission can be reduced to 10bps (institutional rates), the signal becomes viable:
- 0bps: Sharpe 0.52, +6.8% ann
- 10bps: Sharpe 0.26, +2.7% ann
- **This is the simplest path to a working strategy**

### Option B: Reduce Trade Frequency Further
The exit hysteresis (ExStab=10) already reduced trades significantly. Further reductions possible via:
- Longer EMA windows (slower signals = fewer crossovers)
- Higher stability requirements (3-5 days in top quantile before entry)
- Minimum holding period enforcement
- Intersection blend (require BOTH Mario AND Pacman agreement) instead of union

### Option C: Improve Signal Quality
The signal has Sharpe 0.52 at 0 commission — decent but not strong. Improvements could come from:
- Better cross-sectional ranking methods
- Regime detection (reduce trading in choppy markets)
- Volatility-scaled position sizing
- Alternative derivative calculations (original Kappa normalization, Legendre polynomials)
- Expanding the universe beyond top-10 S&P (reduces survivorship bias, increases cross-sectional signal quality)

### Option D: Rethink the Indicator
If the signal can't survive realistic commission, the indicator may need fundamental redesign:
- Move to lower-frequency signals (weekly/monthly rebalancing)
- Use the indicator as a portfolio tilt rather than active trading signal
- Combine with fundamental factors for longer holding periods

---

## Files Modified

| File | Changes |
|------|---------|
| `combined_analysis.py` | MTM fix (lines 552-562), short-side RM fix (lines 578-605), exit hysteresis, T+1 fill delay, DD halt raised |
| `BACKTEST_AUDIT_FINDINGS.md` | This document |

---

## Reproduction Commands

```bash
# Zero commission (true signal quality)
COMMISSION_BPS=0 python combined_analysis.py --mario-blend=zscore_avg --pacman-blend=rank_avg

# 25bps commission (realistic)
python combined_analysis.py --mario-blend=zscore_avg --pacman-blend=rank_avg

# Best tuned config (requires code changes to RM params and run_backtest args)
# See "Current Best Configuration" section above
```

---

## Audit Round 2 (2026-02-21): Fairness Fixes

A second audit identified four additional bugs across both codebases. All have been fixed.

---

### Bug 5: Same-Bar Signal-and-Fill in `combined_analysis.py` (DATA LEAK)

**What happened**: Signals were computed using `self.d2_series[s].loc[dt]` and `self.pacman_series[s].loc[dt]` — indicators derived from **today's closing price** — and trades were then filled at `self.data[sym].loc[dt, 'close']` — **the same closing price**. This is a look-ahead bias: you cannot observe the close, compute cross-sectional rankings, and execute at that same close.

**Fix**: Signal lookup shifted to `prev_dt` (yesterday's close). Fill price changed to `self.data[sym].loc[dt, 'open']` (today's open). Signal is fully observable before the open; fill at the open is realistic and same-day (no T+1 forced delay per user requirement).

---

### Bug 6: Exit-Day MTM Omission Partially Unfixed in `combined_analysis.py`

**What happened**: The original audit fixed MTM ordering for RM stops, but **signal exits** (Step 3, lines ~686–710) still deleted positions from `positions` before the MTM loop ran at the bottom of the day. The close-to-close move on any signal-exit day was silently omitted from the equity curve.

**Fix**: MTM is now computed in **STEP 0** at the top of each day's processing, before any exits (RM stops or signal exits). The MTM loop at the bottom of the loop was removed. For positions entered today (entry_date == dt), MTM = open→close. For held positions, MTM = prev_close→close.

---

### Bug 7: Short-Side HWM Tracking Inverted in `combined_analysis.py`

**What happened**: The high-water-mark for trailing stop logic always tracked the **highest** price (`if current_price > pos['hwm']`), which is correct for longs but wrong for shorts. For a short position, the best price is the **lowest** price reached. This caused trailing stops to never fire correctly on shorts.

**Fix**: HWM update and return calculations are now direction-aware:
- Long: HWM = max price seen; `ret_from_entry = (current - entry) / entry`
- Short: HWM = min price seen; `ret_from_entry = (entry - current) / entry`; `ret_from_hwm = (hwm - current) / hwm`

---

### Bug 8: Rolling `entry_price` Reset in `signal_lab/src/signals/cross_sectional.rs` (CRITICAL)

**What happened**: The held-position MTM block reset `entry_prices[symbol] = bar.close` every bar:
```rust
} else if current_pos != 0.0 {
    // Update entry price for unrealized tracking
    entry_prices.insert(symbol.clone(), bar.close);
}
```
This meant `daily_pnl` for held positions was always `(bar.close - bar.close) / bar.close = 0`. The equity curve was **flat while holding** and only jumped on exit. All intermediate P&L was silently discarded.

**Fix**: Introduced a separate `prev_closes` map updated each bar. `entry_prices` is now fixed at the fill price and never updated. MTM uses incremental `prev_close → close` each bar.

---

### Bug 9: Same-Bar Fill in `signal_lab/src/backtest.rs` and `cross_sectional.rs`

**What happened**: Both Rust backtests filled entries and exits at `bar.close` on the same bar where the signal was generated (which itself uses `bar.close`).

**Fix**: Both now use a **pending order** pattern: signal fires on bar `i` (using `bar.close`), fill executes at `bar[i+1].open`. The loop order is: (1) execute pending fill at open, (2) MTM open→close, (3) compute signal from close and queue pending order.

---

### Files Modified (Round 2)

| File | Changes |
|------|---------|
| `comb_signal_lab/combined_analysis.py` | Signal lookup uses `prev_dt`; fills use `open`; MTM moved to STEP 0 before exits; short HWM direction-aware |
| `signal_lab/src/backtest.rs` | Pending order pattern; fill at `bar.open`; incremental MTM |
| `signal_lab/src/signals/cross_sectional.rs` | Fixed rolling `entry_price` reset; pending order pattern; `prev_closes` map for incremental MTM |

---

### Confirmed Post-Fix Baseline (all bugs fixed, 0 commission)

| Config | Ann Return | Sharpe | Max DD | Trades | Volatility |
|--------|-----------|--------|--------|--------|------------|
| single/single LO | -0.6% | -0.06 | 30.9% | 468 | 6.7% |
| single/single LS | -0.1% | 0.03 | 31.1% | 685 | 8.6% |
| zscore_avg/rank_avg LO | -0.4% | -0.04 | 30.4% | 459 | 6.4% |
| zscore_avg/rank_avg LS | -0.3% | -0.01 | 31.0% | 675 | 6.6% |
| Buy & Hold (EW Top 10) | +19.7% | 1.02 | 37.0% | — | 19.5% |

**The signal has no alpha at 0 commission after fairness fixes.** The previous Sharpe 0.52 (Round 1 "corrected") was still inflated by the same-bar data leak (Bug 5) and the exit-day MTM omission for signal exits (Bug 6). The true gross alpha is approximately zero or slightly negative.

**Root cause summary**: The strategy's apparent edge was entirely an artefact of:
1. Same-bar signal-and-fill (biggest contributor — signal sees close, fills at same close)
2. Exit-day P&L omission on signal exits (losses on exit days not captured)
3. Short HWM inversion (shorts bled unchecked)

**Path forward**: The indicator needs fundamental redesign or the universe/frequency needs to change. See Options A–D in the Path Forward section above.
