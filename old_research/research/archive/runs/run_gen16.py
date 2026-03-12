"""
run_gen16.py — Gen 16: Penalty Box Sweep
=========================================
Phase B1 of the revised priority order (CP2 Section 11.8).

Hypothesis:
    The stop-loss in Gen15_A was partially neutralised by immediate same-day
    re-entry on rebalance days (Scenario A, CP2 Section 7). A penalty box
    prevents re-entry for N trading days after a stop-out, forcing the stop
    to do real work. This should:
      - Eliminate double commission on same-day re-entries
      - Reduce adverse selection (re-entering into continued adverse moves)
      - Improve WinRate (fewer "re-entry into continued decline" trades)
      - Net effect on OOS Calmar: estimated +0.05 to +0.15

Changes vs Gen15_A:
    - penalty_box_days ∈ {0, 1, 5, 21, 42, 63}  (0 = legacy, baseline)
    - regime_aware_penalty_box: True/False
      - When True: degraded=42d, bad=63d (tighter in bad regimes)
    - AdaptivePositionRM min_hold_days=0 for flat stop (Layer 1 fix, CP2 11.6)
    - All other params fixed at Gen15_A values

Signal + Allocator fixed: Gen15_A (composite_ewlsr, VolParity n=20)
RM fixed: AdaptivePositionRM(stop=-6%, hurdle=+3%, trail=-4%) + D2Rev + Regime

Acceptance criterion:
    OOS Calmar >= 1.252 (Gen15_A baseline, now properly tested)
    WinRate >= 58% (vs Gen15_A 57.2%)
    No significant Ann% reduction (>= 8.0%)

Stretch:
    OOS Calmar >= 1.35, Ann% >= 9.0%
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM
from signals import SignalEngine, load_price_data, precompute_indicators
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

PERIODS = [
    ("Full", "2006-01-01", "2024-12-31"),
    ("IS",   "2006-01-01", "2015-12-31"),
    ("OOS",  "2016-01-01", "2024-12-31"),
]

# Gen15_A signal config — fixed for all runs
G15A_SIG = dict(
    mode="composite_ewlsr",
    momentum_lookback=252,
    momentum_skip=21,
    momentum_weight=0.6,
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)

# Gen15_A RM params — fixed
STOP   = -0.06
HURDLE =  0.03
TRAIL  = -0.04


def _make_gen15a_rm() -> CompositeRM:
    """Build Gen15_A RM stack with min_hold_days=0 for flat stop (Layer 1 fix)."""
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=STOP, hwm_hurdle=HURDLE, trail_stop=TRAIL,
        min_hold_days=3,   # trail still gated; flat stop fires freely (engine fix)
        regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(
    price_store: PriceStore,
    indicator_data: dict,
    universe,
    start: str,
    end: str,
    penalty_box_days: int,
    regime_aware: bool,
) -> BacktestEngine:
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(indicator_data=indicator_data, **G15A_SIG),
        rm_policy=_make_gen15a_rm(),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=penalty_box_days,
        regime_aware_penalty_box=regime_aware,
        penalty_box_days_degraded=42 if regime_aware else 0,
        penalty_box_days_bad=63 if regime_aware else 0,
    )


def build_configs() -> dict:
    """
    Sweep penalty_box_days × regime_aware.

    pb0_flat   — 0 days, not regime-aware  (legacy baseline, reproduces Gen15_A bug)
    pb1_flat   — 1 day,  not regime-aware  (minimum: blocks same-day re-entry only)
    pb5_flat   — 5 days, not regime-aware  (one trading week)
    pb21_flat  — 21 days, not regime-aware (one rebalance cycle)
    pb42_flat  — 42 days, not regime-aware (two rebalance cycles)
    pb63_flat  — 63 days, not regime-aware (one quarter)
    pb21_reg   — 21/42/63 days, regime-aware (good/degraded/bad)
    """
    return {
        "pb00_flat": (0,  False),
        "pb01_flat": (1,  False),
        "pb05_flat": (5,  False),
        "pb21_flat": (21, False),
        "pb42_flat": (42, False),
        "pb63_flat": (63, False),
        "pb21_reg":  (21, True),
    }


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)

    print("=" * 80)
    print("TimonSignalLab — Gen 16: Penalty Box Sweep")
    print("Base config: Gen15_A (stop=-6%, hurdle=+3%, trail=-4%, composite_ewlsr)")
    print("Fix applied: flat stop (Layer 1) fires regardless of holding_days (CP2 11.6)")
    print(f"Configs: {list(configs.keys())}")
    print(f"Total runs: {total}")
    print("Baseline (Gen15_A, pb=0): Full Sh=1.177, Ann=8.6%, MDD=-9.0%, OOS Cal=1.252")
    print("=" * 80)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    ind_time = time.time() - t0
    print(f"Precompute done: {ind_time:.1f}s")

    price_store = PriceStore(price_data)
    run_idx = 0
    results = []

    for cfg_name, (pb_days, regime_aware) in configs.items():
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  start, end, pb_days, regime_aware)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                if period_name == "Full":
                    print(f"[{run_idx:3d}/{total}] {cfg_name:<12} pb={pb_days:>2}d "
                          f"reg={str(regime_aware):<5}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:3d}/{total}] {cfg_name:<12} pb={pb_days:>2}d "
                          f"reg={str(regime_aware):<5}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["penalty_box_days"] = pb_days
                m["regime_aware"] = regime_aware
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_name}  {period_name}  ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen16_penalty_box_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # ── Summary tables ────────────────────────────────────────────────────

    oos_df   = df[df["period"] == "OOS"].set_index("config")
    full_df  = df[df["period"] == "Full"].set_index("config")
    is_df    = df[df["period"] == "IS"].set_index("config")

    print("\n" + "=" * 90)
    print("FULL PERIOD (2006-2024, 25bps) — sorted by OOS Calmar")
    print("=" * 90)
    print(f"{'Config':<14} {'pb':>4} {'reg':>5}  "
          f"{'Sh(Full)':>9} {'Ann%':>6} {'MDD%':>7} {'Cal(Full)':>10} "
          f"{'WR%':>6} {'T':>5}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 90)

    for cfg in sorted(configs.keys(), key=lambda c: -oos_df.loc[c, "calmar"] if c in oos_df.index else 0):
        if cfg not in full_df.index or cfg not in oos_df.index:
            continue
        fr = full_df.loc[cfg]
        or_ = oos_df.loc[cfg]
        pb = fr["penalty_box_days"]
        reg = fr["regime_aware"]
        print(f"{cfg:<14} {pb:>4}d {str(reg):<5}  "
              f"{fr['sharpe']:>9.3f} {fr['ann_return_pct']:>6.1f} "
              f"{fr['mdd_pct']:>7.1f} {fr['calmar']:>10.3f} "
              f"{fr.get('win_rate_pct',0):>6.1f} {fr['n_trades']:>5.0f}  "
              f"{or_['sharpe']:>8.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}")

    # ── IS/OOS comparison ─────────────────────────────────────────────────
    print("\n" + "=" * 90)
    print("IS / OOS COMPARISON — sorted by OOS Calmar")
    print("=" * 90)
    print(f"{'Config':<14} {'pb':>4}  "
          f"{'IS Sh':>7} {'IS Ann%':>8} {'IS MDD%':>8} {'IS Cal':>7}  "
          f"{'OOS Sh':>7} {'OOS Ann%':>9} {'OOS MDD%':>9} {'OOS Cal':>8}")
    print("-" * 90)

    for cfg in sorted(configs.keys(), key=lambda c: -oos_df.loc[c, "calmar"] if c in oos_df.index else 0):
        if cfg not in is_df.index or cfg not in oos_df.index:
            continue
        ir = is_df.loc[cfg]
        or_ = oos_df.loc[cfg]
        pb = ir["penalty_box_days"]
        print(f"{cfg:<14} {pb:>4}d  "
              f"{ir['sharpe']:>7.3f} {ir['ann_return_pct']:>8.1f} "
              f"{ir['mdd_pct']:>8.1f} {ir['calmar']:>7.3f}  "
              f"{or_['sharpe']:>7.3f} {or_['ann_return_pct']:>9.1f} "
              f"{or_['mdd_pct']:>9.1f} {or_['calmar']:>8.3f}")

    # ── Acceptance check ──────────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("ACCEPTANCE CHECK: OOS Calmar >= 1.252 AND Ann%(Full) >= 8.0% AND WR >= 58%")
    print("=" * 80)
    accepted = []
    for cfg in configs:
        if cfg not in full_df.index or cfg not in oos_df.index:
            continue
        fr = full_df.loc[cfg]
        or_ = oos_df.loc[cfg]
        if (or_["calmar"] >= 1.252
                and fr["ann_return_pct"] >= 8.0
                and fr.get("win_rate_pct", 0) >= 58.0):
            accepted.append((cfg, fr["penalty_box_days"], or_["calmar"],
                             fr["ann_return_pct"], fr["mdd_pct"],
                             fr.get("win_rate_pct", 0)))

    if accepted:
        accepted.sort(key=lambda x: -x[2])
        print(f"  {'Config':<14} {'pb':>4}  {'OOS Cal':>8}  {'Ann%':>6}  {'MDD%':>7}  {'WR%':>6}")
        for cfg, pb, cal, ann, mdd, wr in accepted:
            print(f"  {cfg:<14} {pb:>4}d  {cal:>8.3f}  {ann:>6.1f}  {mdd:>7.1f}  {wr:>6.1f}")
    else:
        print("  No configs met all acceptance criteria.")
        print("  Best OOS Calmar configs:")
        for cfg in sorted(configs.keys(), key=lambda c: -oos_df.loc[c, "calmar"] if c in oos_df.index else 0)[:3]:
            if cfg not in full_df.index:
                continue
            fr = full_df.loc[cfg]
            or_ = oos_df.loc[cfg]
            print(f"    {cfg:<14} pb={fr['penalty_box_days']:>2}d  "
                  f"OOS Cal={or_['calmar']:.3f}  Ann={fr['ann_return_pct']:.1f}%  "
                  f"WR={fr.get('win_rate_pct',0):.1f}%")

    # ── Stretch goal ──────────────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("STRETCH: OOS Calmar >= 1.35 AND Ann%(Full) >= 9.0%")
    print("=" * 80)
    stretch = []
    for cfg in configs:
        if cfg not in full_df.index or cfg not in oos_df.index:
            continue
        fr = full_df.loc[cfg]
        or_ = oos_df.loc[cfg]
        if or_["calmar"] >= 1.35 and fr["ann_return_pct"] >= 9.0:
            stretch.append((cfg, fr["penalty_box_days"], or_["calmar"],
                            fr["ann_return_pct"], fr["mdd_pct"]))

    if stretch:
        stretch.sort(key=lambda x: -x[2])
        for cfg, pb, cal, ann, mdd in stretch:
            print(f"  {cfg:<14} pb={pb:>2}d  OOS Cal={cal:.3f}  Ann={ann:.1f}%  MDD={mdd:.1f}%")
    else:
        print("  Stretch goal not met.")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
