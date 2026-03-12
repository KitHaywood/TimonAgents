"""
run_gen10.py — Generation 10: Commission Sensitivity + IS/OOS Validation
=========================================================================
Gen 9 winners:
  Config X: TrailStop(-6%)  → Sharpe 1.005, Ann 8.3%, MDD -11.3%, Calmar 0.731
  Config Y: TrailStop(-8%)  → Sharpe 0.933, Ann 8.5%, MDD -14.4%, Calmar 0.594
  Config Z: TrailStop(-20%) → Sharpe 0.793, Ann 9.3%, MDD -17.6%, Calmar 0.528

Questions:
  1. Does Config X survive at 40bps commission? (tight trail = high turnover risk)
  2. IS/OOS split: are results driven by in-sample overfitting?
  3. What is the commission breakeven for each config?
"""
from __future__ import annotations
import time
from datetime import datetime
from pathlib import Path
import pandas as pd
from universe import Universe
from signals import SignalEngine, load_price_data, precompute_indicators
from engine import BacktestEngine, PriceStore
from rm_policy import build_rm_policy
from allocator import build_allocator

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

SIG = {"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
       "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1}

REGIME = {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
          "dd_exit_threshold": -0.25, "force_exit": False,
          "size_mult_degraded": 0.5, "size_mult_bad": 0.0}

D2 = {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3}

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
         "normalise": True}


def trail_rm(pct):
    return {"type": "composite", "policies": [
        {"type": "flat", "trail_stop": -pct, "min_hold_days": 5},
        D2, REGIME,
    ]}


# Full period + IS/OOS splits
PERIODS = [
    ("Full",  "2006-01-01", "2024-12-31"),
    ("IS",    "2006-01-01", "2015-12-31"),
    ("OOS",   "2016-01-01", "2024-12-31"),
]

# Commission levels to test
COMM_LEVELS = [10, 25, 40]

CONFIGS = {
    "X_trail6":  (trail_rm(0.06), "TrailStop(-6%)"),
    "Y_trail8":  (trail_rm(0.08), "TrailStop(-8%)"),
    "Z_trail20": (trail_rm(0.20), "TrailStop(-20%)"),
}


def make_engine(price_store, indicator_data, universe, rm_cfg, comm_bps, start, end):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(
            indicator_data=indicator_data,
            mode=SIG["mode"],
            momentum_lookback=SIG.get("momentum_lookback", 252),
            momentum_skip=SIG.get("momentum_skip", 21),
            momentum_weight=SIG.get("momentum_weight", 0.7),
            pacman_weight=SIG.get("pacman_weight", 0.2),
            mario_weight=SIG.get("mario_weight", 0.1),
        ),
        rm_policy=build_rm_policy(rm_cfg),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=comm_bps,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
    )


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 10: Commission Sensitivity + IS/OOS Validation")
    print("=" * 72)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print("Precomputing indicators...")
    indicator_data = precompute_indicators(price_data, verbose=False)
    price_store = PriceStore(price_data)
    print()

    results = []
    total = len(CONFIGS) * len(COMM_LEVELS) * len(PERIODS)
    i = 0

    # ── Section 1: Commission sensitivity (full period) ───────────────────
    print("=" * 60)
    print("SECTION 1: Commission Sensitivity (Full 2006-2024)")
    print("=" * 60)
    for cfg_name, (rm_cfg, rm_label) in CONFIGS.items():
        for comm in COMM_LEVELS:
            i += 1
            label = f"[{cfg_name}] {rm_label} @ {comm}bps"
            print(f"[{i:2d}/{total}] {label}")
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  rm_cfg, comm, "2006-01-01", "2024-12-31")
                res = eng.run("2006-01-01", "2024-12-31", indicator_data)
                m = res["metrics"]
                daily = res["daily"]
                avg_pos = pd.to_numeric(daily["n_positions"]).mean()
                print(f"       Sharpe={m['sharpe']:.3f}  Ann={m['ann_return_pct']:.1f}%  "
                      f"MDD={m['mdd_pct']:.1f}%  Calmar={m['calmar']:.3f}  "
                      f"Trades={m['n_trades']}  Hold={m['avg_hold_days']:.0f}d  ({time.time()-t0:.1f}s)")
                m["label"] = label
                m["config"] = cfg_name
                m["commission_bps"] = comm
                m["period"] = "Full"
                m["avg_positions"] = round(avg_pos, 1)
                results.append(m)
            except Exception as e:
                print(f"       ERROR: {e}")
                import traceback; traceback.print_exc()

    # ── Section 2: IS/OOS split ───────────────────────────────────────────
    print()
    print("=" * 60)
    print("SECTION 2: IS/OOS Split (25bps)")
    print("=" * 60)
    for cfg_name, (rm_cfg, rm_label) in CONFIGS.items():
        for period_name, start, end in PERIODS:
            i += 1
            label = f"[{cfg_name}] {rm_label} | {period_name}"
            print(f"[{i:2d}/{total}] {label}")
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  rm_cfg, 25, start, end)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                daily = res["daily"]
                avg_pos = pd.to_numeric(daily["n_positions"]).mean()
                print(f"       Sharpe={m['sharpe']:.3f}  Ann={m['ann_return_pct']:.1f}%  "
                      f"MDD={m['mdd_pct']:.1f}%  Calmar={m['calmar']:.3f}  "
                      f"WinRate={m.get('win_rate_pct', 0):.1f}%  "
                      f"Trades={m['n_trades']}  Hold={m['avg_hold_days']:.0f}d  ({time.time()-t0:.1f}s)")
                m["label"] = label
                m["config"] = cfg_name
                m["commission_bps"] = 25
                m["period"] = period_name
                m["avg_positions"] = round(avg_pos, 1)
                results.append(m)
            except Exception as e:
                print(f"       ERROR: {e}")
                import traceback; traceback.print_exc()

    # ── Summary tables ────────────────────────────────────────────────────
    df = pd.DataFrame(results)

    print()
    print("=" * 80)
    print("COMMISSION SENSITIVITY (Full period)")
    print("=" * 80)
    comm_df = df[df["period"] == "Full"].sort_values(["config", "commission_bps"])
    print(f"{'Config':<20} {'Comm':>6} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 65)
    for _, r in comm_df.iterrows():
        print(f"{r['config']:<20} {r['commission_bps']:>6.0f} "
              f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>7.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} {r['n_trades']:>7.0f}")

    print()
    print("=" * 80)
    print("IS/OOS SPLIT (25bps)")
    print("=" * 80)
    oos_df = df[df["commission_bps"] == 25].sort_values(["config", "period"])
    print(f"{'Config':<20} {'Period':<8} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Trades':>7} {'Hold':>6}")
    print("-" * 75)
    for _, r in oos_df.iterrows():
        print(f"{r['config']:<20} {r['period']:<8} "
              f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>7.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
              f"{r['n_trades']:>7.0f} {r['avg_hold_days']:>5.0f}d")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    df.to_csv(RESULTS_DIR / f"gen10_{ts}.csv", index=False)
    print(f"\nSaved: results/gen10_{ts}.csv")


if __name__ == "__main__":
    main()
