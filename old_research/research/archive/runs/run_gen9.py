"""
run_gen9.py — Generation 9: Trail Stop Refinement + Longer Active Universe
===========================================================================
Gen 8 winner: TrailStop(-10% HWM) → Sharpe 0.823, Ann 8.1%, MDD -16.1%, Calmar 0.503

Questions to answer:
  1. What is the optimal trail stop level? (8%, 10%, 12%, 15%)
  2. Does a time-decay trail (tighter after 60d hold) improve Calmar?
  3. Does a 126d active universe window (vs 63d) reduce churn while keeping MDD benefit?
  4. Can we get Ann% back to 10%+ while keeping MDD < -20%?
"""
from __future__ import annotations
import time
from datetime import datetime
from pathlib import Path
import pandas as pd
from universe import Universe
from signals import SignalEngine, load_price_data, precompute_indicators
from engine import BacktestEngine, PriceStore
from rm_policy import build_rm_policy, RMPolicy
from allocator import build_allocator
import numpy as np

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

START, END = "2006-01-01", "2024-12-31"

SIG_BASE = {"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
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


def flat_rm(pct):
    return {"type": "composite", "policies": [
        {"type": "flat", "stop_loss": -pct, "min_hold_days": 5},
        D2, REGIME,
    ]}


RUNS = [
    # ── Gen 8 winners (reference) ─────────────────────────────────────────
    dict(label="[G8b] TrailStop(-10%) — reference",
         signal=SIG_BASE, rm=trail_rm(0.10), alloc=ALLOC, rebalance="monthly"),

    dict(label="[G8a] FlatStop(-8%) — reference",
         signal=SIG_BASE, rm=flat_rm(0.08), alloc=ALLOC, rebalance="monthly"),

    # ── Trail stop level sweep ────────────────────────────────────────────
    dict(label="[T1] TrailStop(-6%)",
         signal=SIG_BASE, rm=trail_rm(0.06), alloc=ALLOC, rebalance="monthly"),

    dict(label="[T2] TrailStop(-8%)",
         signal=SIG_BASE, rm=trail_rm(0.08), alloc=ALLOC, rebalance="monthly"),

    dict(label="[T3] TrailStop(-12%)",
         signal=SIG_BASE, rm=trail_rm(0.12), alloc=ALLOC, rebalance="monthly"),

    dict(label="[T4] TrailStop(-15%)",
         signal=SIG_BASE, rm=trail_rm(0.15), alloc=ALLOC, rebalance="monthly"),

    dict(label="[T5] TrailStop(-20%)",
         signal=SIG_BASE, rm=trail_rm(0.20), alloc=ALLOC, rebalance="monthly"),

    # ── Active universe 126d (longer window, less churn) ─────────────────
    dict(label="[AU1] ActiveUniverse(126d,top30) + NoStop",
         signal={**SIG_BASE, "active_universe_window": 126, "active_universe_top_n": 30},
         rm={"type": "composite", "policies": [D2, REGIME]},
         alloc=ALLOC, rebalance="monthly"),

    dict(label="[AU2] ActiveUniverse(126d,top30) + Trail(-10%)",
         signal={**SIG_BASE, "active_universe_window": 126, "active_universe_top_n": 30},
         rm=trail_rm(0.10), alloc=ALLOC, rebalance="monthly"),

    dict(label="[AU3] ActiveUniverse(126d,top30) + Trail(-12%)",
         signal={**SIG_BASE, "active_universe_window": 126, "active_universe_top_n": 30},
         rm=trail_rm(0.12), alloc=ALLOC, rebalance="monthly"),

    dict(label="[AU4] ActiveUniverse(126d,top25) + Trail(-10%)",
         signal={**SIG_BASE, "active_universe_window": 126, "active_universe_top_n": 25},
         rm=trail_rm(0.10), alloc=ALLOC, rebalance="monthly"),

    # ── Trail + flat combined (tight trail, wider flat as backstop) ───────
    dict(label="[TF1] Trail(-15%) + FlatStop(-20%)",
         signal=SIG_BASE,
         rm={"type": "composite", "policies": [
             {"type": "flat", "trail_stop": -0.15, "stop_loss": -0.20, "min_hold_days": 5},
             D2, REGIME,
         ]},
         alloc=ALLOC, rebalance="monthly"),

    dict(label="[TF2] Trail(-12%) + FlatStop(-18%)",
         signal=SIG_BASE,
         rm={"type": "composite", "policies": [
             {"type": "flat", "trail_stop": -0.12, "stop_loss": -0.18, "min_hold_days": 5},
             D2, REGIME,
         ]},
         alloc=ALLOC, rebalance="monthly"),

    # ── Weekly rebalance with best trail ─────────────────────────────────
    dict(label="[W1] TrailStop(-10%) + weekly",
         signal=SIG_BASE, rm=trail_rm(0.10), alloc=ALLOC, rebalance="weekly"),

    dict(label="[W2] TrailStop(-12%) + weekly",
         signal=SIG_BASE, rm=trail_rm(0.12), alloc=ALLOC, rebalance="weekly"),

    # ── AU(126d) + best trail + weekly ────────────────────────────────────
    dict(label="[AUW] AU(126d) + Trail(-12%) + weekly",
         signal={**SIG_BASE, "active_universe_window": 126, "active_universe_top_n": 30},
         rm=trail_rm(0.12), alloc=ALLOC, rebalance="weekly"),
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
    print("TimonSignalLab — Gen 9: Trail Stop Refinement + Longer AU Window")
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
    print("=" * 100)
    print("SUMMARY (sorted by Calmar)")
    print("=" * 100)
    print(f"{'Label':<52} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Exp%':>6} {'Pos':>5} {'Trades':>7} {'Hold':>6}")
    print("-" * 108)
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
    pd.DataFrame(results).to_csv(RESULTS_DIR / f"gen9_{ts}.csv", index=False)
    print(f"\nSaved: results/gen9_{ts}.csv")


if __name__ == "__main__":
    main()
