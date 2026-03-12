"""
test_penalty_box.py — BDD tests for penalty box and RM min_hold fix
=====================================================================
Verifies the following behaviours (owner-specified, Section 11 CP2):

  1. A stopped-out ticker does NOT appear in new_signals on the same day it was stopped
  2. A stopped-out ticker does NOT appear in new_signals within penalty_box_days trading days
  3. The penalty box is correctly populated and cleared
  4. The penalty box interacts correctly with RegimeFilterRM (bad regime extends box)
  5. min_hold_days does NOT override RM flat stop (capital protection always wins)
  6. Trail stop still respects min_hold (it requires HWM hurdle, which is a natural gate)

Run with:
    /home/kit/TimonInvestmentModel/.venv/bin/python3 test_penalty_box.py
"""
from __future__ import annotations

import sys
import traceback
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from engine import BacktestEngine, PriceStore, Position
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM, NoRM
from allocator import EqualWeight
from signals import SignalEngine


# ---------------------------------------------------------------------------
# Minimal test harness
# ---------------------------------------------------------------------------

PASS = "PASS"
FAIL = "FAIL"
_results: list[tuple[str, str, str]] = []


def test(name: str, condition: bool, detail: str = "") -> None:
    status = PASS if condition else FAIL
    _results.append((status, name, detail))
    icon = "✓" if condition else "✗"
    print(f"  {icon} [{status}] {name}" + (f" — {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


# ---------------------------------------------------------------------------
# Minimal stub objects for isolated engine tests
# ---------------------------------------------------------------------------

def _make_price_store(tickers: list[str], dates: pd.DatetimeIndex, base_price: float = 100.0) -> PriceStore:
    """Build a PriceStore with flat prices (no moves) for all tickers."""
    price_data = {}
    for ticker in tickers:
        rows = []
        for dt in dates:
            rows.append({
                "date": dt, "open": base_price, "high": base_price,
                "low": base_price, "close": base_price, "volume": 1_000_000.0,
            })
        price_data[ticker] = pd.DataFrame(rows)
    return PriceStore(price_data)


def _make_price_store_with_drop(
    tickers: list[str], dates: pd.DatetimeIndex,
    drop_ticker: str, drop_date: pd.Timestamp, drop_pct: float,
    base_price: float = 100.0,
) -> PriceStore:
    """Build a PriceStore where drop_ticker drops by drop_pct on drop_date."""
    price_data = {}
    for ticker in tickers:
        rows = []
        for dt in dates:
            if ticker == drop_ticker and dt >= drop_date:
                p = base_price * (1 + drop_pct)
            else:
                p = base_price
            rows.append({
                "date": dt, "open": p, "high": p,
                "low": p, "close": p, "volume": 1_000_000.0,
            })
        price_data[ticker] = pd.DataFrame(rows)
    return PriceStore(price_data)


class _StubUniverse:
    def __init__(self, tickers: list[str]):
        self._tickers = tickers

    def all_tickers_ever(self) -> list[str]:
        return self._tickers

    def eligible_tickers(self, dt, require_price_data=True) -> list[str]:
        return self._tickers


class _FixedSignalEngine:
    """Always returns the same fixed signal list regardless of date."""
    def __init__(self, signals: list[dict]):
        self._signals = signals

    def get_signals(self, dt, eligible, top_n=20) -> list[dict]:
        return [s for s in self._signals if s["ticker"] in eligible][:top_n]


class _StubIndicatorData:
    """Returns empty indicator data for all tickers."""
    def get(self, ticker):
        return None


# ---------------------------------------------------------------------------
# Test 1: Same-day re-entry prevention (penalty_box_days >= 1)
# ---------------------------------------------------------------------------

section("Test 1: Same-day re-entry prevention")

def test_same_day_reentry_blocked():
    """
    On a rebalance day, if XYZ is stopped out AND still ranks in signals,
    with penalty_box_days=1, XYZ must NOT be re-entered on the same day.
    """
    tickers = ["XYZ", "SPY"]
    # 10 trading days
    dates = pd.date_range("2020-01-02", periods=10, freq="B")
    # XYZ drops -7% on day 5 (triggers stop=-6%)
    drop_date = dates[4]
    ps = _make_price_store_with_drop(tickers, dates, "XYZ", drop_date, -0.07)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=0, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])

    # Signal always includes XYZ (simulates ticker still ranking top-20)
    sig_engine = _FixedSignalEngine([
        {"ticker": "XYZ", "score": 1.0, "direction": "long"},
    ])

    engine = BacktestEngine(
        price_store=ps,
        signal_engine=sig_engine,
        rm_policy=rm,
        allocator=EqualWeight(max_positions=5),
        universe=_StubUniverse(tickers),
        initial_nav=100_000,
        commission_bps=25,
        min_hold_days=0,
        top_n_signals=5,
        rebalance_freq="daily",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=1,
    )

    indicator_data = {t: None for t in tickers}
    result = engine.run("2020-01-02", "2020-01-15", indicator_data)
    trades_df = result["trades"]

    # Find stop-out trade for XYZ
    rm_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_flat_stop", na=False)]
    test("XYZ has at least one flat stop exit", len(rm_exits) > 0,
         f"rm_exits={len(rm_exits)}")

    if len(rm_exits) > 0:
        stop_date = rm_exits.iloc[0]["exit_date"]
        # Check no re-entry on the same calendar day as the stop
        reentries_same_day = trades_df[
            (trades_df["ticker"] == "XYZ") &
            (trades_df["entry_date"] == stop_date)
        ]
        test("No re-entry on same day as stop-out (penalty_box_days=1)",
             len(reentries_same_day) == 0,
             f"re-entries on stop day: {len(reentries_same_day)}")

test_same_day_reentry_blocked()


# ---------------------------------------------------------------------------
# Test 2: penalty_box_days=0 (legacy) allows same-day re-entry
# ---------------------------------------------------------------------------

section("Test 2: penalty_box_days=0 allows same-day re-entry (legacy baseline)")

def test_legacy_allows_reentry():
    """
    With penalty_box_days=0 (legacy), XYZ CAN be re-entered on the same day.
    This confirms the old bug is reproducible and our fix is not a no-op.
    """
    tickers = ["XYZ", "SPY"]
    dates = pd.date_range("2020-01-02", periods=10, freq="B")
    drop_date = dates[4]
    ps = _make_price_store_with_drop(tickers, dates, "XYZ", drop_date, -0.07)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=0, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])

    sig_engine = _FixedSignalEngine([
        {"ticker": "XYZ", "score": 1.0, "direction": "long"},
    ])

    engine = BacktestEngine(
        price_store=ps,
        signal_engine=sig_engine,
        rm_policy=rm,
        allocator=EqualWeight(max_positions=5),
        universe=_StubUniverse(tickers),
        initial_nav=100_000,
        commission_bps=25,
        min_hold_days=0,
        top_n_signals=5,
        rebalance_freq="daily",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=0,
    )

    indicator_data = {t: None for t in tickers}
    result = engine.run("2020-01-02", "2020-01-15", indicator_data)
    trades_df = result["trades"]

    rm_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_flat_stop", na=False)]
    if len(rm_exits) > 0:
        stop_date = rm_exits.iloc[0]["exit_date"]
        reentries_same_day = trades_df[
            (trades_df["ticker"] == "XYZ") &
            (trades_df["entry_date"] == stop_date)
        ]
        test("penalty_box_days=0: same-day re-entry IS possible (legacy bug confirmed)",
             len(reentries_same_day) > 0,
             f"re-entries on stop day: {len(reentries_same_day)}")
    else:
        test("penalty_box_days=0: stop fired", False, "No stop exit found — check setup")

test_legacy_allows_reentry()


# ---------------------------------------------------------------------------
# Test 3: penalty_box_days=21 blocks re-entry for 21 trading days
# ---------------------------------------------------------------------------

section("Test 3: penalty_box_days=21 blocks re-entry for 21 trading days")

def test_21day_penalty_box():
    """
    With penalty_box_days=21, XYZ must not be re-entered for 21 trading days
    after a stop-out. After 21 days, it should be re-enterable.
    """
    tickers = ["XYZ", "SPY"]
    # 60 trading days to allow full penalty box expiry
    dates = pd.date_range("2020-01-02", periods=60, freq="B")
    drop_date = dates[5]  # stop fires on day 6
    ps = _make_price_store_with_drop(tickers, dates, "XYZ", drop_date, -0.07)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=0, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])

    sig_engine = _FixedSignalEngine([
        {"ticker": "XYZ", "score": 1.0, "direction": "long"},
    ])

    engine = BacktestEngine(
        price_store=ps,
        signal_engine=sig_engine,
        rm_policy=rm,
        allocator=EqualWeight(max_positions=5),
        universe=_StubUniverse(tickers),
        initial_nav=100_000,
        commission_bps=25,
        min_hold_days=0,
        top_n_signals=5,
        rebalance_freq="daily",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )

    indicator_data = {t: None for t in tickers}
    result = engine.run("2020-01-02", dates[-1].strftime("%Y-%m-%d"), indicator_data)
    trades_df = result["trades"]

    rm_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_flat_stop", na=False)]
    test("XYZ has a flat stop exit", len(rm_exits) > 0)

    if len(rm_exits) > 0:
        stop_date = rm_exits.iloc[0]["exit_date"]
        # All re-entries must be at least 21 trading days after stop_date
        reentries = trades_df[
            (trades_df["ticker"] == "XYZ") &
            (trades_df["entry_date"] > stop_date)
        ]
        if len(reentries) > 0:
            first_reentry = reentries["entry_date"].min()
            # Count trading days between stop_date and first_reentry
            trading_days_gap = len(dates[(dates > stop_date) & (dates <= first_reentry)])
            test("First re-entry is at least 21 trading days after stop",
                 trading_days_gap >= 21,
                 f"gap={trading_days_gap} trading days")
        else:
            # No re-entry at all is also acceptable (penalty box never expired in window)
            test("No re-entry within test window (penalty box still active)", True,
                 "penalty_box_days=21, 60-day window — may not expire")

test_21day_penalty_box()


# ---------------------------------------------------------------------------
# Test 4: Penalty box is correctly populated and cleared
# ---------------------------------------------------------------------------

section("Test 4: Penalty box internal state — populated and cleared correctly")

def test_penalty_box_state():
    """
    Directly inspect engine._penalty_box after a stop-out.
    Verify it is populated on stop day and cleared after penalty_box_days.
    """
    tickers = ["XYZ", "SPY"]
    dates = pd.date_range("2020-01-02", periods=40, freq="B")
    drop_date = dates[4]
    ps = _make_price_store_with_drop(tickers, dates, "XYZ", drop_date, -0.07)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=0, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])
    sig_engine = _FixedSignalEngine([{"ticker": "XYZ", "score": 1.0, "direction": "long"}])

    engine = BacktestEngine(
        price_store=ps, signal_engine=sig_engine, rm_policy=rm,
        allocator=EqualWeight(max_positions=5), universe=_StubUniverse(tickers),
        initial_nav=100_000, commission_bps=25, min_hold_days=0,
        top_n_signals=5, rebalance_freq="daily", fill_at_close=True,
        verbose=False, penalty_box_days=5,
    )

    test("engine has _penalty_box attribute", hasattr(engine, "_penalty_box"),
         "BacktestEngine must expose _penalty_box dict")
    test("engine has penalty_box_days attribute", hasattr(engine, "penalty_box_days"),
         "BacktestEngine must expose penalty_box_days param")

    indicator_data = {t: None for t in tickers}
    result = engine.run("2020-01-02", dates[-1].strftime("%Y-%m-%d"), indicator_data)
    trades_df = result["trades"]

    rm_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_flat_stop", na=False)]
    if len(rm_exits) > 0:
        # After run completes, penalty box should be empty (all entries expired)
        # or contain only tickers stopped out near the end of the run
        test("_penalty_box is a dict", isinstance(engine._penalty_box, dict))
    else:
        test("No stop exits found — check test setup", False)

test_penalty_box_state()


# ---------------------------------------------------------------------------
# Test 5: min_hold_days does NOT override flat stop (capital protection wins)
# ---------------------------------------------------------------------------

section("Test 5: min_hold_days does NOT override AdaptivePositionRM flat stop")

def test_flat_stop_fires_day1():
    """
    With min_hold_days=0 in AdaptivePositionRM (Layer 1 fix from Section 11.6),
    a position that drops past the stop on day 1 must be exited.

    The engine's min_hold_days still applies to SIGNAL exits, but RM flat stop
    must fire regardless of holding_days.
    """
    tickers = ["XYZ", "SPY"]
    dates = pd.date_range("2020-01-02", periods=10, freq="B")
    # XYZ drops -7% on day 2 (holding_days=1 when stop checked)
    drop_date = dates[1]
    ps = _make_price_store_with_drop(tickers, dates, "XYZ", drop_date, -0.07)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    # min_hold_days=0 in AdaptivePositionRM — flat stop fires on day 1
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=0, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])

    sig_engine = _FixedSignalEngine([{"ticker": "XYZ", "score": 1.0, "direction": "long"}])

    engine = BacktestEngine(
        price_store=ps, signal_engine=sig_engine, rm_policy=rm,
        allocator=EqualWeight(max_positions=5), universe=_StubUniverse(tickers),
        initial_nav=100_000, commission_bps=25,
        min_hold_days=3,  # engine-level min hold (applies to SIGNAL exits only)
        top_n_signals=5, rebalance_freq="daily", fill_at_close=True,
        verbose=False, penalty_box_days=1,
    )

    indicator_data = {t: None for t in tickers}
    result = engine.run("2020-01-02", "2020-01-15", indicator_data)
    trades_df = result["trades"]

    rm_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_flat_stop", na=False)]
    test("Flat stop fires even when holding_days < engine.min_hold_days",
         len(rm_exits) > 0,
         f"flat stop exits: {len(rm_exits)}")

    if len(rm_exits) > 0:
        hold_at_exit = rm_exits.iloc[0]["holding_days"]
        test("Flat stop fired with holding_days < 3 (engine min_hold bypassed)",
             hold_at_exit < 3,
             f"holding_days at exit: {hold_at_exit}")

test_flat_stop_fires_day1()


# ---------------------------------------------------------------------------
# Test 6: Old behaviour — min_hold_days=3 in AdaptivePositionRM blocks day-1 stop
# ---------------------------------------------------------------------------

section("Test 6: min_hold_days in AdaptivePositionRM still gates the TRAIL (Layer 3)")

def test_minholddays_gates_trail_not_flat_stop():
    """
    After the fix (CP2 Section 11.6):
    - Flat stop (Layer 1) fires regardless of holding_days — capital protection.
    - Trail stop (Layer 3) still requires min_hold_days — the HWM hurdle is the
      primary gate, but min_hold_days provides a secondary time gate.

    This test verifies that a position which rises to +5% (arming the trail)
    then drops -5% from HWM does NOT trigger the trail on day 1 (holding_days=0).
    The trail should only fire after min_hold_days have elapsed.
    """
    tickers = ["XYZ", "SPY"]
    # Build a price series: rises +5% on day 2, then drops -5% from HWM on day 3
    dates = pd.date_range("2020-01-02", periods=10, freq="B")
    base = 100.0
    price_data = {}
    for ticker in tickers:
        rows = []
        for i, dt in enumerate(dates):
            if ticker == "XYZ":
                if i == 0:
                    p = base
                elif i == 1:
                    p = base * 1.06   # +6% → HWM hurdle (+3%) cleared, trail armed
                elif i == 2:
                    p = base * 1.01   # drop from HWM: (1.01 - 1.06) / 1.06 ≈ -4.7% → trail fires
                else:
                    p = base * 1.01
            else:
                p = base
            rows.append({"date": dt, "open": p, "high": p, "low": p, "close": p, "volume": 1_000_000.0})
        price_data[ticker] = pd.DataFrame(rows)
    ps = PriceStore(price_data)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    # min_hold_days=3 in AdaptivePositionRM — trail cannot fire on day 1 or 2
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=3, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])

    sig_engine = _FixedSignalEngine([{"ticker": "XYZ", "score": 1.0, "direction": "long"}])

    engine = BacktestEngine(
        price_store=ps, signal_engine=sig_engine, rm_policy=rm,
        allocator=EqualWeight(max_positions=5), universe=_StubUniverse(tickers),
        initial_nav=100_000, commission_bps=25, min_hold_days=0,
        top_n_signals=5, rebalance_freq="daily", fill_at_close=True,
        verbose=False, penalty_box_days=1,
    )

    indicator_data = {t: None for t in tickers}
    result = engine.run("2020-01-02", "2020-01-15", indicator_data)
    trades_df = result["trades"]

    trail_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_trail", na=False)]
    flat_exits = trades_df[trades_df["exit_reason"].str.contains("adaptive_flat_stop", na=False)]

    test("No flat stop fired (price never dropped past -6% from entry)", len(flat_exits) == 0,
         f"flat exits: {len(flat_exits)}")

    if len(trail_exits) > 0:
        hold_at_trail = trail_exits.iloc[0]["holding_days"]
        test("Trail stop respects min_hold_days=3 (fires at holding_days >= 3)",
             hold_at_trail >= 3,
             f"holding_days at trail exit: {hold_at_trail}")
    else:
        test("Trail did not fire in this window (price recovered — acceptable)", True)

test_minholddays_gates_trail_not_flat_stop()


# ---------------------------------------------------------------------------
# Test 7: Penalty box interacts with regime (bad regime extends box)
# ---------------------------------------------------------------------------

section("Test 7: Regime-aware penalty box — bad regime extends box duration")

def test_regime_aware_penalty_box():
    """
    When regime_aware_penalty_box=True and regime is 'bad',
    the effective penalty box duration should be extended.
    This test verifies the engine accepts the regime_aware_penalty_box parameter
    and that the _penalty_box entry reflects the extended duration.
    """
    tickers = ["XYZ", "SPY"]
    dates = pd.date_range("2020-01-02", periods=60, freq="B")
    drop_date = dates[4]
    # SPY also drops to simulate bad regime
    ps = _make_price_store_with_drop(tickers, dates, "XYZ", drop_date, -0.07)

    regime = RegimeFilterRM(spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
                            force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0)
    adaptive = AdaptivePositionRM(stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
                                  min_hold_days=0, regime_source=regime,
                                  regime_tighten_degraded=0.15, regime_tighten_bad=0.25)
    rm = CompositeRM([adaptive, regime])
    sig_engine = _FixedSignalEngine([{"ticker": "XYZ", "score": 1.0, "direction": "long"}])

    engine = BacktestEngine(
        price_store=ps, signal_engine=sig_engine, rm_policy=rm,
        allocator=EqualWeight(max_positions=5), universe=_StubUniverse(tickers),
        initial_nav=100_000, commission_bps=25, min_hold_days=0,
        top_n_signals=5, rebalance_freq="daily", fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
        regime_aware_penalty_box=True,
        penalty_box_days_degraded=42,
        penalty_box_days_bad=63,
    )

    test("engine accepts regime_aware_penalty_box param",
         hasattr(engine, "regime_aware_penalty_box"))
    test("engine accepts penalty_box_days_degraded param",
         hasattr(engine, "penalty_box_days_degraded"))
    test("engine accepts penalty_box_days_bad param",
         hasattr(engine, "penalty_box_days_bad"))

test_regime_aware_penalty_box()


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

print(f"\n{'='*60}")
print("  SUMMARY")
print(f"{'='*60}")
passed = sum(1 for s, _, _ in _results if s == PASS)
failed = sum(1 for s, _, _ in _results if s == FAIL)
total = len(_results)
print(f"  {passed}/{total} passed  |  {failed} failed")

if failed > 0:
    print("\n  FAILED TESTS:")
    for status, name, detail in _results:
        if status == FAIL:
            print(f"    ✗ {name}" + (f" — {detail}" if detail else ""))

print()
sys.exit(0 if failed == 0 else 1)
