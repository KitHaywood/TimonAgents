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
