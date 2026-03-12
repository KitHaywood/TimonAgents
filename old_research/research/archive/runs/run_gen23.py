"""
run_gen23.py — Gen 23: Lower Momentum Gate with Gen19 RM
=========================================================
Motivation: Gen19 uses mom>=0.50 (very restrictive, T=406). Lowering the gate
to 0.30-0.45 increases trade count and avg exposure while keeping WR decent.
This was never tested with the Gen19 RM (s04_h05_t03) — only with the Gen18 RM.

Sweep:
  - mom_threshold ∈ {0.00, 0.20, 0.30, 0.35, 0.40, 0.45, 0.50}
  - Gen19 RM (stop=-4%, hurdle=+5%, trail=-3%)
  - Both monthly and weekly rebalance

Acceptance: OOS Ann% > 14.2% (Gen19 baseline) with OOS Cal >= 2.0.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM
from signals import SignalEngine, load_price_data, precompute_indicators, compute_momentum_signal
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

MOM_THRESHOLDS = [0.00, 0.20, 0.30, 0.35, 0.40, 0.45, 0.50]
REBAL_FREQS = ["monthly", "weekly"]


class MomFilterSignalEngine(SignalEngine):
    def __init__(self, *args, min_mom_threshold=0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold

    def get_signals(self, dt, eligible_tickers, top_n=20):
        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))
        if self.min_mom_threshold <= 0.0:
            return signals[:top_n]
        raw_mom = compute_momentum_signal(
            self.indicator_data, dt, eligible_tickers,
            lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
        )
        filtered = [s for s in signals if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]
        return filtered[:top_n]


def _make_rm():
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.04, hwm_hurdle=0.05, trail_stop=-0.03,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, mom_thr, rebal_freq):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=MomFilterSignalEngine(
            indicator_data=indicator_data,
            min_mom_threshold=mom_thr,
            **G17_SIG,
        ),
        rm_policy=_make_rm(),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=rebal_freq,
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


SWEEP_CONFIGS = []
for mom_thr in MOM_THRESHOLDS:
    for rebal in REBAL_FREQS:
        label = f"mom{int(mom_thr*100):03d}_{rebal[:1]}"
        SWEEP_CONFIGS.append((label, mom_thr, rebal))


def main():
    total = len(SWEEP_CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 23: Lower Momentum Gate with Gen19 RM")
    print(f"mom_thresholds: {MOM_THRESHOLDS}")
    print(f"rebalance: {REBAL_FREQS}")
    print(f"RM: stop=-4%, hurdle=+5%, trail=-3%, pb=21")
    print(f"Configs: {len(SWEEP_CONFIGS)}  |  Total runs: {total}")
    print("=" * 90)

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

    for cfg_label, mom_thr, rebal_freq in SWEEP_CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, mom_thr, rebal_freq)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                daily_df = res["daily"]
                avg_exp = (daily_df["gross_exposure"] / daily_df["nav"]).mean() * 100

                if period_name == "Full":
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<14} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"AvgExp={avg_exp:.0f}% ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<14} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_label
                m["period"] = period_name
                m["mom_threshold"] = mom_thr
                m["rebalance_freq"] = rebal_freq
                m["avg_exposure_pct"] = round(avg_exp, 2)
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_label} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen23_gate_sweep_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")

    print("\n" + "=" * 120)
    print("MOMENTUM GATE SWEEP — RESULTS (sorted by OOS Ann%)")
    print("=" * 120)
    print(f"{'Config':<16} {'Mom':>5} {'Rebal':>6}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7} "
          f"{'WR%':>5} {'T':>5} {'AvgExp%':>8}  "
          f"{'Sh(OOS)':>7} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 120)

    oos_sorted = oos_df.sort_values("ann_return_pct", ascending=False)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        print(f"{cfg:<16} {fr.get('mom_threshold',0):>5.2f} {fr.get('rebalance_freq','')[:1]:>6}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f} "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f} "
              f"{fr.get('avg_exposure_pct',0):>8.0f}  "
              f"{or_['sharpe']:>7.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}")

    # ── Gate sensitivity (weekly) ─────────────────────────────────────────
    print("\n" + "=" * 80)
    print("GATE SENSITIVITY (weekly rebalance)")
    print("=" * 80)
    for mom_thr in MOM_THRESHOLDS:
        key = f"mom{int(mom_thr*100):03d}_w"
        if key in oos_df.index and key in full_df.index:
            fr = full_df.loc[key]
            or_ = oos_df.loc[key]
            print(f"  mom>={mom_thr:.2f}  T={fr['n_trades']:.0f}  WR={fr.get('win_rate_pct',0):.1f}%  "
                  f"AvgExp={fr.get('avg_exposure_pct',0):.0f}%  "
                  f"Full Ann={fr['ann_return_pct']:.1f}%  MDD={fr['mdd_pct']:.1f}%  "
                  f"OOS Ann={or_['ann_return_pct']:.1f}%  OOS Cal={or_['calmar']:.3f}")

    # ── Gate sensitivity (monthly) ────────────────────────────────────────
    print("\n" + "=" * 80)
    print("GATE SENSITIVITY (monthly rebalance)")
    print("=" * 80)
    for mom_thr in MOM_THRESHOLDS:
        key = f"mom{int(mom_thr*100):03d}_m"
        if key in oos_df.index and key in full_df.index:
            fr = full_df.loc[key]
            or_ = oos_df.loc[key]
            print(f"  mom>={mom_thr:.2f}  T={fr['n_trades']:.0f}  WR={fr.get('win_rate_pct',0):.1f}%  "
                  f"AvgExp={fr.get('avg_exposure_pct',0):.0f}%  "
                  f"Full Ann={fr['ann_return_pct']:.1f}%  MDD={fr['mdd_pct']:.1f}%  "
                  f"OOS Ann={or_['ann_return_pct']:.1f}%  OOS Cal={or_['calmar']:.3f}")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
