"""
run_gen8.py — Generation 8: Active Universe + Position Stop
============================================================
Tests the next layer of improvements on top of Gen 7 best config:
  Gen 7 best: Composite + VolParity(norm,20) + D2Reversal + RegimeFilter(no_exit)
              Sharpe 0.778, Ann 10.9%, MDD -24.2%, Calmar 0.450

New levers:
  A. Active universe pre-filter (rolling 63d composite score)
  B. Individual position stop (-8%, -12%, -15% from entry, fires at open)
  C. Shorter hold via weekly rebalance
  D. Combinations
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

START, END = "2006-01-01", "2024-12-31"

# Gen 7 best signal config
SIG = {"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
       "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1}

# Gen 7 best RM
RM_GEN7 = {"type": "composite", "policies": [
    {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
    {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
     "dd_exit_threshold": -0.25, "force_exit": False,
     "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
]}

# Gen 7 best allocator
ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
         "normalise": True}

RUNS = [
    # ── Gen 7 baseline (reference) ────────────────────────────────────────
    dict(label="[G7] D2Rev+Regime(no_exit) — reference",
         signal=SIG, rm=RM_GEN7, alloc=ALLOC,
         rebalance="monthly"),

    # ── A: Active universe pre-filter variants ────────────────────────────
    dict(label="[A1] + ActiveUniverse(63d,top30)",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 30},
         rm=RM_GEN7, alloc=ALLOC, rebalance="monthly"),

    dict(label="[A2] + ActiveUniverse(63d,top25)",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 25},
         rm=RM_GEN7, alloc=ALLOC, rebalance="monthly"),

    dict(label="[A3] + ActiveUniverse(42d,top30)",
         signal={**SIG, "active_universe_window": 42, "active_universe_top_n": 30},
         rm=RM_GEN7, alloc=ALLOC, rebalance="monthly"),

    dict(label="[A4] + ActiveUniverse(63d,top30,dd_pen=1.0)",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 30,
                 "active_universe_dd_penalty": 1.0, "active_universe_mom_weight": 0.5},
         rm=RM_GEN7, alloc=ALLOC, rebalance="monthly"),

    # ── B: Individual position stop ───────────────────────────────────────
    dict(label="[B1] + FlatStop(-8%)",
         signal=SIG,
         rm={"type": "composite", "policies": [
             {"type": "flat", "stop_loss": -0.08, "min_hold_days": 5},
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc=ALLOC, rebalance="monthly"),

    dict(label="[B2] + FlatStop(-12%)",
         signal=SIG,
         rm={"type": "composite", "policies": [
             {"type": "flat", "stop_loss": -0.12, "min_hold_days": 5},
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc=ALLOC, rebalance="monthly"),

    dict(label="[B3] + TrailStop(-10% from HWM)",
         signal=SIG,
         rm={"type": "composite", "policies": [
             {"type": "flat", "trail_stop": -0.10, "min_hold_days": 5},
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc=ALLOC, rebalance="monthly"),

    # ── C: Active universe + position stop combined ───────────────────────
    dict(label="[C1] + ActiveUniverse(63d) + FlatStop(-10%)",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 30},
         rm={"type": "composite", "policies": [
             {"type": "flat", "stop_loss": -0.10, "min_hold_days": 5},
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc=ALLOC, rebalance="monthly"),

    dict(label="[C2] + ActiveUniverse(63d) + TrailStop(-10%)",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 30},
         rm={"type": "composite", "policies": [
             {"type": "flat", "trail_stop": -0.10, "min_hold_days": 5},
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc=ALLOC, rebalance="monthly"),

    # ── D: Weekly rebalance variants ──────────────────────────────────────
    dict(label="[D1] + ActiveUniverse(63d) + weekly",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 30},
         rm=RM_GEN7, alloc=ALLOC, rebalance="weekly"),

    dict(label="[D2] + ActiveUniverse(63d) + FlatStop(-10%) + weekly",
         signal={**SIG, "active_universe_window": 63, "active_universe_top_n": 30},
         rm={"type": "composite", "policies": [
             {"type": "flat", "stop_loss": -0.10, "min_hold_days": 5},
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc=ALLOC, rebalance="weekly"),
]


def make_engine(price_store, indicator_data, universe, run_cfg):
    sig = run_cfg["signal"]
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(
            indicator_data=indicator_data,
            mode=sig["mode"],
            momentum_lookback=sig.get("momentum_lookback", 252),
            momentum_skip=sig.get("momentum_skip", 21),
            momentum_weight=sig.get("momentum_weight", 0.7),
            pacman_weight=sig.get("pacman_weight", 0.2),
            mario_weight=sig.get("mario_weight", 0.1),
            active_universe_window=sig.get("active_universe_window", 0),
            active_universe_top_n=sig.get("active_universe_top_n", 30),
            active_universe_dd_penalty=sig.get("active_universe_dd_penalty", 0.5),
            active_universe_mom_weight=sig.get("active_universe_mom_weight", 0.5),
        ),
        rm_policy=build_rm_policy(run_cfg["rm"]),
        allocator=build_allocator(run_cfg["alloc"]),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=run_cfg["rebalance"],
        fill_at_close=True,
        verbose=False,
    )


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 8: Active Universe + Position Stop")
    print("=" * 72)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print("Precomputing indicators...")
    indicator_data = precompute_indicators(price_data, verbose=False)
    price_store = PriceStore(price_data)

    spy = price_data.get("SPY", pd.DataFrame()).copy()
    spy["date"] = pd.to_datetime(spy["date"])
    spy = spy[(spy["date"] >= START) & (spy["date"] <= END)].sort_values("date")
    spy_rets = spy["close"].pct_change().dropna()
    spy_sharpe = spy_rets.mean() / spy_rets.std() * (252 ** 0.5)
    n_years = len(spy) / 252
    spy_ann = (spy["close"].iloc[-1] / spy["close"].iloc[0]) ** (1 / n_years) - 1
    spy_hwm = spy["close"].cummax()
    spy_mdd = ((spy["close"] - spy_hwm) / spy_hwm).min() * 100
    print(f"\nSPY B&H: Sharpe={spy_sharpe:.3f}  Ann={spy_ann*100:.1f}%  MDD={spy_mdd:.1f}%\n")

    results = []
    n = len(RUNS)
    for i, run_cfg in enumerate(RUNS, 1):
        label = run_cfg["label"]
        print(f"[{i:2d}/{n}] {label}")
        t0 = time.time()
        try:
            eng = make_engine(price_store, indicator_data, universe, run_cfg)
            res = eng.run(START, END, indicator_data)
            m = res["metrics"]
            daily = res["daily"]
            daily["date"] = pd.to_datetime(daily["date"])
            avg_pos = daily["n_positions"].mean()

            print(f"       Sharpe={m['sharpe']:.3f}  Ann={m['ann_return_pct']:.1f}%  "
                  f"MDD={m['mdd_pct']:.1f}%  Calmar={m['calmar']:.3f}  "
                  f"Exp={m['avg_exposure_pct']:.1f}%  Trades={m['n_trades']}  "
                  f"Hold={m['avg_hold_days']:.0f}d  Pos={avg_pos:.1f}  ({time.time()-t0:.1f}s)")

            m["label"] = label
            m["avg_positions"] = round(avg_pos, 1)
            m["rebalance"] = run_cfg["rebalance"]
            results.append(m)
        except Exception as e:
            print(f"       ERROR: {e}")
            import traceback; traceback.print_exc()

    print()
    print("=" * 95)
    print("SUMMARY (sorted by Calmar)")
    print("=" * 95)
    print(f"{'Label':<52} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Exp%':>6} {'Pos':>5} {'Trades':>7} {'Hold':>6}")
    print("-" * 105)
    for r in sorted(results, key=lambda x: x.get("calmar", -99), reverse=True):
        print(f"{r.get('label',''):<52} "
              f"{r.get('sharpe',0):>7.3f} "
              f"{r.get('ann_return_pct',0):>7.1f} "
              f"{r.get('mdd_pct',0):>7.1f} "
              f"{r.get('calmar',0):>7.3f} "
              f"{r.get('avg_exposure_pct',0):>6.1f} "
              f"{r.get('avg_positions',0):>5.1f} "
              f"{r.get('n_trades',0):>7d} "
              f"{r.get('avg_hold_days',0):>5.0f}d")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    pd.DataFrame(results).to_csv(RESULTS_DIR / f"gen8_{ts}.csv", index=False)
    print(f"\nSaved: results/gen8_{ts}.csv")


if __name__ == "__main__":
    main()
