"""
run_regime.py — Regime filter + position count + T-close fill comparison
=========================================================================
Tests the three fixes against the baseline:
1. T-close fill (vs T+1 open)
2. VolParity normalised (20 positions vs 6)
3. RegimeFilterRM (SPY 200d MA gate)
4. PortfolioDrawdownExitRM (circuit breaker)
5. Combinations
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

START, END, COMM = "2006-01-01", "2024-12-31", 25

BEST_SIGNAL = {"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
               "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1}

RUNS = [
    # ── Baseline (new defaults: T-close, 20 positions, no regime) ─────────
    dict(label="[BASE] T-close + VolParity(norm,20) + NoRM",
         signal=BEST_SIGNAL, rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── Regime: no-force-exit (best from round 1) ─────────────────────────
    dict(label="[R1] + RegimeFilter(200d,no_exit)",
         signal=BEST_SIGNAL,
         rm={"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
             "dd_exit_threshold": -0.25, "force_exit": False,
             "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── Regime: force-exit with wider vol threshold ────────────────────────
    dict(label="[R2] + RegimeFilter(200d,force,vol>35%)",
         signal=BEST_SIGNAL,
         rm={"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.35,
             "dd_exit_threshold": -0.20, "force_exit": True,
             "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── PortDD circuit breaker (fixed cooldown) ────────────────────────────
    dict(label="[R3] + PortDD(-12%,cooldown=20d)",
         signal=BEST_SIGNAL,
         rm={"type": "portfolio_dd_exit", "exit_threshold": -0.12,
             "cooldown_days": 20, "spy_ma_window": 20},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    dict(label="[R4] + PortDD(-15%,cooldown=30d)",
         signal=BEST_SIGNAL,
         rm={"type": "portfolio_dd_exit", "exit_threshold": -0.15,
             "cooldown_days": 30, "spy_ma_window": 20},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── Regime(no_exit) + PortDD combined ─────────────────────────────────
    dict(label="[R5] + RegimeFilter(no_exit) + PortDD(-15%,30d)",
         signal=BEST_SIGNAL,
         rm={"type": "composite", "policies": [
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
             {"type": "portfolio_dd_exit", "exit_threshold": -0.15,
              "cooldown_days": 30, "spy_ma_window": 20},
         ]},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── Regime(force) only on vol spike (not MA) ──────────────────────────
    dict(label="[R6] + RegimeFilter(vol>30%,force,no_MA)",
         signal=BEST_SIGNAL,
         rm={"type": "regime_filter", "spy_ma_window": 9999, "vol_threshold": 0.30,
             "dd_exit_threshold": -0.20, "force_exit": True,
             "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── D2Reversal + Regime(no_exit) ──────────────────────────────────────
    dict(label="[R7] + D2Reversal + RegimeFilter(no_exit)",
         signal=BEST_SIGNAL,
         rm={"type": "composite", "policies": [
             {"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
             {"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
              "dd_exit_threshold": -0.25, "force_exit": False,
              "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         ]},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="monthly", fill_at_close=True),

    # ── Weekly rebalance + regime(no_exit) ────────────────────────────────
    dict(label="[R8] + RegimeFilter(no_exit) + weekly",
         signal=BEST_SIGNAL,
         rm={"type": "regime_filter", "spy_ma_window": 200, "vol_threshold": 0.30,
             "dd_exit_threshold": -0.25, "force_exit": False,
             "size_mult_degraded": 0.5, "size_mult_bad": 0.0},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                "normalise": True},
         rebalance="weekly", fill_at_close=True),
]


def make_engine(price_store, indicator_data, universe, run_cfg):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(
            indicator_data=indicator_data,
            mode=run_cfg["signal"]["mode"],
            momentum_lookback=run_cfg["signal"].get("momentum_lookback", 252),
            momentum_skip=run_cfg["signal"].get("momentum_skip", 21),
            momentum_weight=run_cfg["signal"].get("momentum_weight", 0.7),
            pacman_weight=run_cfg["signal"].get("pacman_weight", 0.2),
            mario_weight=run_cfg["signal"].get("mario_weight", 0.1),
        ),
        rm_policy=build_rm_policy(run_cfg["rm"]),
        allocator=build_allocator(run_cfg["alloc"]),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=COMM,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=run_cfg["rebalance"],
        fill_at_close=run_cfg.get("fill_at_close", True),
        verbose=False,
    )


def main():
    print("=" * 70)
    print("TimonSignalLab — Regime Filter + Position Count + T-Close Test")
    print("=" * 70)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print("Precomputing indicators...")
    indicator_data = precompute_indicators(price_data, verbose=False)
    price_store = PriceStore(price_data)

    # Benchmarks
    spy = price_data.get("SPY", pd.DataFrame()).copy()
    spy["date"] = pd.to_datetime(spy["date"])
    spy = spy[(spy["date"] >= START) & (spy["date"] <= END)].sort_values("date")
    spy_ret = (spy["close"].iloc[-1] / spy["close"].iloc[0] - 1)
    n_years = len(spy) / 252
    spy_ann = (1 + spy_ret) ** (1 / n_years) - 1
    spy_rets = spy["close"].pct_change().dropna()
    spy_sharpe = spy_rets.mean() / spy_rets.std() * (252 ** 0.5)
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

            # Year-by-year for context
            daily["date"] = pd.to_datetime(daily["date"])
            daily["year"] = daily["date"].dt.year
            worst_yr = daily.groupby("year")["drawdown"].min().min() * 100
            avg_pos = daily["n_positions"].mean()

            print(f"       Sharpe={m['sharpe']:.3f}  Ann={m['ann_return_pct']:.1f}%  "
                  f"MDD={m['mdd_pct']:.1f}%  Calmar={m['calmar']:.3f}  "
                  f"Exp={m['avg_exposure_pct']:.1f}%  Trades={m['n_trades']}  "
                  f"Hold={m['avg_hold_days']:.0f}d  AvgPos={avg_pos:.1f}  ({time.time()-t0:.1f}s)")

            m["label"] = label
            m["avg_positions"] = round(avg_pos, 1)
            m["fill_at_close"] = run_cfg.get("fill_at_close", True)
            results.append(m)
        except Exception as e:
            print(f"       ERROR: {e}")
            import traceback; traceback.print_exc()

    print()
    print("=" * 90)
    print("SUMMARY (sorted by Calmar — best risk-adjusted)")
    print("=" * 90)
    print(f"{'Label':<52} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Exp%':>6} {'Pos':>5} {'Trades':>7}")
    print("-" * 100)
    for r in sorted(results, key=lambda x: x.get("calmar", -99), reverse=True):
        print(f"{r.get('label',''):<52} "
              f"{r.get('sharpe',0):>7.3f} "
              f"{r.get('ann_return_pct',0):>7.1f} "
              f"{r.get('mdd_pct',0):>7.1f} "
              f"{r.get('calmar',0):>7.3f} "
              f"{r.get('avg_exposure_pct',0):>6.1f} "
              f"{r.get('avg_positions',0):>5.1f} "
              f"{r.get('n_trades',0):>7d}")

    # Save
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    pd.DataFrame(results).to_csv(RESULTS_DIR / f"regime_test_{ts}.csv", index=False)
    print(f"\nSaved: results/regime_test_{ts}.csv")


if __name__ == "__main__":
    main()
