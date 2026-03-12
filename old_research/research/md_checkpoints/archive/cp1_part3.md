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
