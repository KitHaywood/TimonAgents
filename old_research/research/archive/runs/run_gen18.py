"""
run_gen18.py — Gen 18: Momentum Threshold Entry Gate Sweep
===========================================================
Phase C: Signal quality improvement via hard entry filter.

Diagnostic findings (diagnose_signal.py):
  - Hold period is the dominant WinRate predictor (1-5d: WR=12%, 31-63d: WR=78%)
  - Top 25% by 252d momentum (>=0.42): WR=62.2% vs 54.7% overall (+7.5pp)
  - ER filter is NOT useful as entry gate (entry ER ≈ universe ER, kills too many trades)
  - Pacman top quartile: WR=53.9% (no improvement over baseline)

Hypothesis:
  Adding a hard minimum 252d momentum threshold at entry will:
  1. Raise WinRate by filtering out low-momentum entries
  2. Reduce trade count (fewer entries, but higher quality)
  3. Improve OOS Calmar if WinRate gain > Ann% loss from fewer trades

Sweep:
  min_mom_252 ∈ {0.0, 0.10, 0.20, 0.30, 0.40, 0.50}
  (0.0 = no filter = Gen17 baseline)

Implementation: add min_momentum_threshold param to SignalEngine.get_signals()
  - After ranking, filter out tickers with raw 252d momentum < threshold
  - This is a hard gate, not a re-ranking

Base config: Gen17 champion (s06_h02_t04, pb=21)
Acceptance: OOS Calmar >= 1.536 (Gen17 champion) AND WinRate >= 58%
Stretch:    OOS Calmar >= 1.65 AND Full Ann% >= 9.0%
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM
from signals import (
    SignalEngine, load_price_data, precompute_indicators,
    compute_momentum_signal, _cross_sectional_rank,
)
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

G17_SIG = dict(
    mode="composite_ewlsr",
    momentum_lookback=252,
    momentum_skip=21,
    momentum_weight=0.6,
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)

# Momentum thresholds to sweep
MOM_THRESHOLDS = [0.0, 0.10, 0.20, 0.30, 0.40, 0.50]


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.06, hwm_hurdle=0.02, trail_stop=-0.04,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


class MomFilterSignalEngine(SignalEngine):
    """
    SignalEngine subclass that adds a hard minimum 252d momentum threshold.

    After computing the composite ranked signal, tickers whose raw 252d
    momentum (at T-1, skip 21d) is below min_mom_threshold are excluded.
    This is a hard gate applied before top_n selection.
    """

    def __init__(self, *args, min_mom_threshold: float = 0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold

    def get_signals(self, dt, eligible_tickers, top_n=20):
        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))

        if self.min_mom_threshold <= 0.0:
            return signals[:top_n]

        # Compute raw 252d momentum for all eligible tickers
        raw_mom = compute_momentum_signal(
            self.indicator_data, dt, eligible_tickers,
            lookback_days=self.momentum_lookback,
            skip_days=self.momentum_skip,
        )

        # Filter: keep only tickers with raw momentum >= threshold
        filtered = [
            s for s in signals
            if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold
        ]
        return filtered[:top_n]


def make_engine(price_store, indicator_data, universe, min_mom_thr):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=MomFilterSignalEngine(
            indicator_data=indicator_data,
            min_mom_threshold=min_mom_thr,
            **G17_SIG,
        ),
        rm_policy=_make_rm(),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


def main():
    configs = {f"mom{int(t*100):03d}": t for t in MOM_THRESHOLDS}
    total = len(configs) * len(PERIODS)

    print("=" * 80)
    print("TimonSignalLab — Gen 18: Momentum Threshold Entry Gate Sweep")
    print(f"Thresholds: {MOM_THRESHOLDS}")
    print(f"Total runs: {total}")
    print("Baseline (Gen17, mom>=0.0): OOS Cal=1.536, Full Ann=8.8%, WR=54.7%")
    print("Diagnostic: top 25% by mom (>=0.42) → WR=62.2%, mean P&L=+3.27%")
    print("=" * 80)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=False)
    ind_time = time.time() - t0
    print(f"Precompute done: {ind_time:.1f}s")

    price_store = PriceStore(price_data)
    run_idx = 0
    results = []

    for cfg_name, mom_thr in configs.items():
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, mom_thr)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                if period_name == "Full":
                    print(f"[{run_idx:2d}/{total}] {cfg_name}  mom>={mom_thr:.2f}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:2d}/{total}] {cfg_name}  mom>={mom_thr:.2f}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["min_mom_threshold"] = mom_thr
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:2d}/{total}] {cfg_name}  {period_name}  ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen18_mom_gate_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos = df[df["period"] == "OOS"].set_index("config")
    full = df[df["period"] == "Full"].set_index("config")
    is_ = df[df["period"] == "IS"].set_index("config")

    # ── Summary table ─────────────────────────────────────────────────────
    print("\n" + "=" * 100)
    print("MOMENTUM GATE SWEEP — FULL RESULTS (sorted by OOS Calmar)")
    print("=" * 100)
    print(f"{'Config':<12} {'mom>=':>6}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7} {'WR%':>6} {'T':>5}  "
          f"{'Sh(IS)':>7} {'Cal(IS)':>8}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 100)

    sorted_cfgs = sorted(configs.keys(), key=lambda c: -oos.loc[c, "calmar"] if c in oos.index else 0)
    for cfg in sorted_cfgs:
        if cfg not in full.index:
            continue
        fr = full.loc[cfg]
        ir = is_.loc[cfg] if cfg in is_.index else {}
        or_ = oos.loc[cfg] if cfg in oos.index else {}
        thr = fr["min_mom_threshold"]
        print(f"{cfg:<12} {thr:>6.2f}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f} "
              f"{fr.get('win_rate_pct',0):>6.1f} {fr['n_trades']:>5.0f}  "
              f"{ir.get('sharpe', 0):>7.3f} {ir.get('calmar', 0):>8.3f}  "
              f"{or_.get('sharpe', 0):>8.3f} {or_.get('ann_return_pct', 0):>10.1f} "
              f"{or_.get('calmar', 0):>9.3f}")

    # ── Acceptance check ──────────────────────────────────────────────────
    GEN17_OOS_CAL = 1.536
    print("\n" + "=" * 80)
    print(f"ACCEPTANCE: OOS Calmar > {GEN17_OOS_CAL} (beat Gen17) AND WinRate >= 58%")
    print("=" * 80)
    beats = []
    for cfg, thr in configs.items():
        if cfg not in oos.index or cfg not in full.index:
            continue
        cal = oos.loc[cfg, "calmar"]
        ann = full.loc[cfg, "ann_return_pct"]
        wr  = full.loc[cfg].get("win_rate_pct", 0)
        mdd = full.loc[cfg, "mdd_pct"]
        if cal > GEN17_OOS_CAL and wr >= 58.0:
            beats.append((cfg, thr, cal, ann, mdd, wr))

    if beats:
        beats.sort(key=lambda x: -x[2])
        print(f"  {'Config':<12} {'mom>=':>6}  {'OOS Cal':>8}  {'Ann%':>6}  {'MDD%':>7}  {'WR%':>6}")
        for cfg, thr, cal, ann, mdd, wr in beats:
            print(f"  {cfg:<12} {thr:>6.2f}  {cal:>8.3f}  {ann:>6.1f}  {mdd:>7.1f}  {wr:>6.1f}  ← NEW CHAMPION")
    else:
        print("  No config beats Gen17 on both OOS Calmar AND WinRate.")
        print("  Best OOS Calmar configs:")
        for cfg in sorted_cfgs[:3]:
            if cfg not in full.index or cfg not in oos.index:
                continue
            fr = full.loc[cfg]
            or_ = oos.loc[cfg]
            print(f"    {cfg:<12} mom>={fr['min_mom_threshold']:.2f}  "
                  f"OOS Cal={or_['calmar']:.3f}  Ann={fr['ann_return_pct']:.1f}%  "
                  f"WR={fr.get('win_rate_pct',0):.1f}%  T={fr['n_trades']:.0f}")

    # ── WinRate vs trade count tradeoff ───────────────────────────────────
    print("\n" + "=" * 80)
    print("WINRATE vs TRADE COUNT TRADEOFF")
    print("=" * 80)
    print(f"  {'mom>=':>6}  {'T(Full)':>8}  {'WR%(Full)':>10}  {'Ann%(Full)':>11}  {'OOS Cal':>8}")
    print(f"  {'─'*55}")
    for cfg, thr in sorted(configs.items(), key=lambda x: x[1]):
        if cfg not in full.index or cfg not in oos.index:
            continue
        fr = full.loc[cfg]
        or_ = oos.loc[cfg]
        print(f"  {thr:>6.2f}  {fr['n_trades']:>8.0f}  "
              f"{fr.get('win_rate_pct',0):>10.1f}  "
              f"{fr['ann_return_pct']:>11.1f}  {or_['calmar']:>8.3f}")

    # ── Stretch goal ──────────────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("STRETCH: OOS Calmar >= 1.65 AND Full Ann% >= 9.0%")
    print("=" * 80)
    stretch = [(cfg, thr, oos.loc[cfg, "calmar"], full.loc[cfg, "ann_return_pct"])
               for cfg, thr in configs.items()
               if cfg in oos.index and cfg in full.index
               and oos.loc[cfg, "calmar"] >= 1.65
               and full.loc[cfg, "ann_return_pct"] >= 9.0]
    if stretch:
        for cfg, thr, cal, ann in sorted(stretch, key=lambda x: -x[2]):
            print(f"  {cfg}  mom>={thr:.2f}  OOS Cal={cal:.3f}  Ann={ann:.1f}%")
    else:
        print("  Stretch goal not met.")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
