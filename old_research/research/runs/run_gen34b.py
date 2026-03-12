"""
run_gen34b.py — Gen 34B: Reactive Rebalance (fill_on_exit)
============================================================
Objective: solve the #1 structural issue — when RM fires mid-week, cash sits
idle until the next weekly rebalance. The new fill_on_exit engine flag triggers
immediate re-allocation from the signal bench whenever freed cash exceeds a
threshold (as % of NAV).

Approach:
  Phase A: REF — Gen32 baseline (no fill_on_exit)
  Phase B: fill_on_exit with varying thresholds (5-20% NAV freed)
           → tests how aggressive the reactive fill should be
  Phase C: fill_on_exit + flatter allocator (from 34a insights)
           → combines reactive fill with more positions
  Phase D: fill_on_exit + penalty box interaction
           → shorter pb + reactive fill = maximum re-deployment speed
  Phase E: Combined — reactive fill + wide RM + flat alloc + soft regime

Engine change: fill_on_exit=True, fill_on_exit_threshold=X
When cash/NAV > threshold on a non-rebalance day, engine re-runs signals
and allocates from bench immediately.
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import (
    AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM,
)
from signals import (
    SignalEngine, _cross_sectional_rank, load_price_data, precompute_indicators,
    compute_momentum_signal,
)
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

START, END = "2006-01-01", "2024-12-31"
OOS_START  = "2016-01-01"
INITIAL_NAV = 1_000_000


# ── Signal weight presets ──────────────────────────────────────────────

SIG_V3_BASE = dict(
    momentum_weight=0.45, pacman_weight=0.15,
    mario_weight=0.10, ewlsr_weight=0.10,
    trend_persist_weight=0.10, vol_d2_weight=0.10,
)

SIG_G29 = dict(
    momentum_weight=0.6, pacman_weight=0.2,
    mario_weight=0.1, ewlsr_weight=0.1,
    trend_persist_weight=0.0, vol_d2_weight=0.0,
)


# ── MomFilter subclass ────────────────────────────────────────────────

class MomFilterSignalEngine(SignalEngine):
    def __init__(self, *args, min_mom_threshold=0.0,
                 require_abs_positive=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold
        self.require_abs_positive = require_abs_positive

    def get_signals(self, dt, eligible_tickers, top_n=20):
        if self.require_abs_positive:
            abs_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=252, skip_days=0,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if abs_mom.get(t, -999) > 0.0]
        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))
        if self.min_mom_threshold > 0.0:
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
            )
            signals = [s for s in signals
                       if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]
        return signals[:top_n]


# ── Helpers ────────────────────────────────────────────────────────────

def _make_rm(stop, hurdle, trail, tighten_deg=0.40, tighten_bad=0.20,
             size_mult_bad=0.50):
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=size_mult_bad,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=stop, hwm_hurdle=hurdle, trail_stop=trail,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=tighten_deg, regime_tighten_bad=tighten_bad,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def _sw(conc, vb, mpp, min_pos=10, invest=0.95):
    return {"type": "score_weighted", "max_positions": 20,
            "min_positions": min_pos, "concentration": conc,
            "vol_blend": vb, "max_position_pct": mpp,
            "min_position_pct": 0.02, "invest_pct": invest}


# ── Config builder ─────────────────────────────────────────────────────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE A: REFERENCE — Gen32 baseline (NO fill_on_exit)
    # ══════════════════════════════════════════════════════════════════════
    _add("REF_gen32_nofill", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=_sw(2.0, 0.2, 0.15, min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
        fill_on_exit=False, fill_threshold=0.05,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE B: Reactive fill threshold sweep
    # Gen32 allocator, Gen32 RM — only change is fill_on_exit=True
    # Threshold = minimum cash/NAV to trigger reactive rebalance
    # Lower threshold = more reactive (fills smaller gaps)
    # Higher threshold = only fills after major stops (less churn)
    # ══════════════════════════════════════════════════════════════════════
    for thresh in [0.05, 0.08, 0.10, 0.15, 0.20]:
        _add(f"B_fill_t{int(thresh*100):02d}",
             dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=_sw(2.0, 0.2, 0.15, min_pos=10, invest=0.95),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=14,
            fill_on_exit=True, fill_threshold=thresh,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE C: Reactive fill + flatter allocator
    # Key hypothesis: fill_on_exit + more positions → higher steady-state
    # exposure and smoother equity curve
    # ══════════════════════════════════════════════════════════════════════
    for conc in [1.0, 1.25, 1.5]:
        for thresh in [0.05, 0.10]:
            _add(f"C_c{int(conc*100):03d}_ft{int(thresh*100):02d}",
                 dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=_sw(conc, 0.2, 0.10, min_pos=14, invest=0.95),
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.50,
                rebalance_freq="weekly", pb=14,
                fill_on_exit=True, fill_threshold=thresh,
            ))

    # Flatter + wider RM
    for conc in [1.0, 1.25]:
        for thresh in [0.05, 0.10]:
            _add(f"C_c{int(conc*100):03d}_ft{int(thresh*100):02d}_wideRM",
                 dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=_sw(conc, 0.2, 0.10, min_pos=14, invest=0.95),
                stop=-0.06, hurdle=0.04, trail=-0.04,
                tighten_deg=0.30, tighten_bad=0.15,
                size_mult_bad=0.65,
                rebalance_freq="weekly", pb=14,
                fill_on_exit=True, fill_threshold=thresh,
            ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE D: Reactive fill + penalty box interaction
    # Hypothesis: shorter pb + reactive fill → positions replaced faster
    # after stops, maintaining high exposure
    # ══════════════════════════════════════════════════════════════════════
    for pb in [3, 5, 7, 10]:
        for thresh in [0.05, 0.10]:
            _add(f"D_pb{pb:02d}_ft{int(thresh*100):02d}",
                 dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=_sw(1.5, 0.2, 0.10, min_pos=14, invest=0.95),
                stop=-0.05, hurdle=0.03, trail=-0.04,
                tighten_deg=0.35, tighten_bad=0.18,
                size_mult_bad=0.50,
                rebalance_freq="weekly", pb=pb,
                fill_on_exit=True, fill_threshold=thresh,
            ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE E: Combined best — reactive fill + flat alloc + wide RM + soft regime
    # ══════════════════════════════════════════════════════════════════════
    for conc in [1.0, 1.25]:
        for pb in [5, 7]:
            for smb in [0.50, 0.65]:
                _add(f"E_c{int(conc*100):03d}_pb{pb:02d}_smb{int(smb*100):02d}",
                     dict(
                    mode="composite_v3", sig_weights=SIG_V3_BASE,
                    mom_thr=0.05, abs_pos=False,
                    alloc_cfg=_sw(conc, 0.25, 0.10, min_pos=14, invest=0.95),
                    stop=-0.06, hurdle=0.04, trail=-0.04,
                    tighten_deg=0.25, tighten_bad=0.12,
                    size_mult_bad=smb,
                    rebalance_freq="weekly", pb=pb,
                    fill_on_exit=True, fill_threshold=0.08,
                ))

    # E_bonus: Gen29 signal + reactive fill
    for conc in [1.0, 1.25]:
        _add(f"E_c{int(conc*100):03d}_g29_fill",
             dict(
            mode="composite_ewlsr", sig_weights=SIG_G29,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=_sw(conc, 0.25, 0.10, min_pos=14, invest=0.95),
            stop=-0.06, hurdle=0.04, trail=-0.04,
            tighten_deg=0.25, tighten_bad=0.12,
            size_mult_bad=0.65,
            rebalance_freq="weekly", pb=7,
            fill_on_exit=True, fill_threshold=0.08,
        ))

    # E_invest100: full investment + reactive fill
    _add("E_c100_invest100_fill",
         dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=_sw(1.0, 0.25, 0.10, min_pos=14, invest=1.0),
        stop=-0.06, hurdle=0.04, trail=-0.04,
        tighten_deg=0.25, tighten_bad=0.12,
        size_mult_bad=0.65,
        rebalance_freq="weekly", pb=5,
        fill_on_exit=True, fill_threshold=0.05,
    ))

    return configs


# ── Periods ────────────────────────────────────────────────────────────

PERIODS = [
    ("Full", START, END),
    ("OOS",  OOS_START, END),
]


# ── Engine builder ─────────────────────────────────────────────────────

def make_engine(price_store, indicator_data, universe, cfg):
    sig_eng = MomFilterSignalEngine(
        indicator_data=indicator_data,
        min_mom_threshold=cfg["mom_thr"],
        require_abs_positive=cfg["abs_pos"],
        mode=cfg["mode"],
        momentum_lookback=252, momentum_skip=21,
        ewlsr_col="ewlsr_w10_l01",
        **cfg["sig_weights"],
    )
    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(
            cfg["stop"], cfg["hurdle"], cfg["trail"],
            cfg["tighten_deg"], cfg["tighten_bad"],
            cfg["size_mult_bad"],
        ),
        allocator=build_allocator(cfg["alloc_cfg"]),
        universe=universe,
        initial_nav=INITIAL_NAV,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=cfg["rebalance_freq"],
        fill_at_close=True,
        verbose=False,
        penalty_box_days=cfg["pb"],
        fill_on_exit=cfg.get("fill_on_exit", False),
        fill_on_exit_threshold=cfg.get("fill_threshold", 0.05),
    )


# ── Regime-aware position counting ────────────────────────────────────

def _classify_regime_days(daily_df, price_store):
    spy_df = price_store._data.get("SPY")
    if spy_df is None:
        avg = float(daily_df["n_positions"].mean()) if "n_positions" in daily_df.columns else 0.0
        return avg, avg, 1.0

    spy_arr = spy_df["close"].reindex(daily_df["date"]).ffill()
    spy_ma200 = spy_arr.rolling(200, min_periods=100).mean()
    good_mask = spy_arr >= spy_ma200

    n_pos = daily_df.set_index("date")["n_positions"]
    avg_good = float(n_pos[good_mask.reindex(n_pos.index, fill_value=False)].mean()) if good_mask.any() else 0.0
    avg_all = float(n_pos.mean())
    pct_good = float(good_mask.sum()) / max(len(good_mask), 1)
    return avg_good, avg_all, pct_good


def _exposure_stats(daily_df):
    if "gross_exposure" not in daily_df.columns or "nav" not in daily_df.columns:
        return 0.0, 0.0, 0.0
    exp_pct = daily_df["gross_exposure"] / daily_df["nav"] * 100
    return float(exp_pct.mean()), float(exp_pct.min()), float(exp_pct.max())


# ── Multiprocessing globals (set in main, shared via fork COW) ─────────

_G_PRICE_STORE = None
_G_INDICATOR_DATA = None
_G_UNIVERSE = None

N_WORKERS = int(os.environ.get("SWEEP_WORKERS", 5))


# ── Single run worker ──────────────────────────────────────────────────

def _run_single(args):
    run_idx, total, cfg_label, cfg, period_name, start, end = args
    price_store, indicator_data, universe = _G_PRICE_STORE, _G_INDICATOR_DATA, _G_UNIVERSE
    t0 = time.time()
    try:
        eng = make_engine(price_store, indicator_data, universe, cfg)
        result = eng.run(start, end, indicator_data)
        m = result["metrics"]
        daily_df = result["daily"]

        avg_pos_good, avg_pos_all, pct_good = _classify_regime_days(daily_df, price_store)
        exp_avg, exp_min, exp_max = _exposure_stats(daily_df)

        n_years = max((pd.Timestamp(end) - pd.Timestamp(start)).days / 365.25, 0.5)
        trades_per_yr = m["n_trades"] / n_years

        elapsed = time.time() - t0
        row = {
            "config": cfg_label, "period": period_name,
            "sharpe": m["sharpe"], "ann_pct": m["ann_return_pct"],
            "mdd_pct": m["mdd_pct"], "calmar": m["calmar"],
            "wr_pct": m["win_rate_pct"], "n_trades": m["n_trades"],
            "avg_exp": exp_avg, "exp_min": exp_min, "exp_max": exp_max,
            "avg_pos_good": round(avg_pos_good, 1),
            "avg_pos": round(avg_pos_all, 1),
            "avg_hold": m["avg_hold_days"],
            "trades_yr": round(trades_per_yr, 1),
            "elapsed": round(elapsed, 1),
        }
        return row, None
    except Exception as e:
        import traceback
        return None, f"{cfg_label} {period_name}: {e}\n{traceback.format_exc()}"


# ── Scoring ────────────────────────────────────────────────────────────

def _score_row(r):
    gap = 0.0
    gap += max(22.0 - r["ann_pct"], 0) * 3.0
    gap += max(-12.0 - r["mdd_pct"], 0) * 2.0
    gap += max(12.0 - r["avg_pos_good"], 0) * 1.5
    gap += max(15.0 - r["avg_hold"], 0) * 1.0
    gap += max(70.0 - r["avg_exp"], 0) * 0.5
    return gap


# ── Main ───────────────────────────────────────────────────────────────

def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    print("=" * 130, flush=True)
    print("TimonSignalLab — Gen 34B: Reactive Rebalance (fill_on_exit)", flush=True)
    print(f"  Targets: 22%+ Ann | ≥-12% MDD | ≥12 pos (good) | ≥15d hold | ≥70% exposure", flush=True)
    print(f"  Configs: {len(configs)}  |  Periods: {len(PERIODS)}  |  Total runs: {total}", flush=True)
    print("=" * 130, flush=True)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...", flush=True)
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print(f"Loaded {len(price_data)} tickers", flush=True)

    print("Precomputing indicators...", flush=True)
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"Precompute done: {time.time()-t0:.1f}s\n", flush=True)

    price_store = PriceStore(price_data)

    # Set module globals for fork-based COW sharing with worker processes
    global _G_PRICE_STORE, _G_INDICATOR_DATA, _G_UNIVERSE
    _G_PRICE_STORE = price_store
    _G_INDICATOR_DATA = indicator_data
    _G_UNIVERSE = universe

    tasks = []
    run_idx = 0
    for cfg_label, cfg in configs:
        for period_name, start, end in PERIODS:
            run_idx += 1
            tasks.append((
                run_idx, total, cfg_label, cfg, period_name, start, end,
            ))

    results = []
    errors = []
    print(f"Running with {N_WORKERS} workers (set SWEEP_WORKERS env to override)\n", flush=True)
    with Pool(processes=N_WORKERS) as pool:
        for task, (row, err) in zip(tasks, pool.imap(_run_single, tasks)):
            if err:
                errors.append(err)
                print(f"[{task[0]:3d}/{total}]  ERROR: {err.split(chr(10))[0]}", flush=True)
            elif row:
                results.append(row)
                r = row
                meets_ann  = r["ann_pct"] >= 22
                meets_mdd  = r["mdd_pct"] >= -12
                meets_pos  = r["avg_pos_good"] >= 12
                meets_hold = r["avg_hold"] >= 15
                meets_exp  = r["avg_exp"] >= 70
                all_met = meets_ann and meets_mdd and meets_pos and meets_hold and meets_exp
                tag = ("★" if all_met and r["period"] == "Full"
                       else "✓" if meets_ann and meets_mdd and r["period"] == "Full"
                       else " ")
                print(f"[{task[0]:3d}/{total}]{tag} {r['config']:45s} {r['period']:5s}  "
                      f"Ann={r['ann_pct']:5.1f}% MDD={r['mdd_pct']:6.1f}% "
                      f"Cal={r['calmar']:6.3f} Sh={r['sharpe']:5.3f} "
                      f"PosG={r['avg_pos_good']:4.1f} Hold={r['avg_hold']:4.1f}d "
                      f"Exp={r['avg_exp']:4.0f}% [{r['exp_min']:3.0f}-{r['exp_max']:3.0f}%] "
                      f"Churn={r['trades_yr']:4.0f}/yr ({r['elapsed']:.0f}s)", flush=True)

    # Save CSV
    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen34b_reactive_rebal_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}", flush=True)

    if errors:
        print(f"\n{len(errors)} errors occurred:", flush=True)
        for e in errors[:5]:
            print(f"  {e.split(chr(10))[0]}", flush=True)

    # ── Summary tables ─────────────────────────────────────────────────
    full = df[df["period"] == "Full"].copy()

    # ★ All targets
    print("\n" + "=" * 130, flush=True)
    print("★ ALL TARGETS MET: Ann≥22% | MDD≥-12% | PosG≥12 | Hold≥15d | Exp≥70%", flush=True)
    print("=" * 130, flush=True)
    hits = full[(full["ann_pct"] >= 22) & (full["mdd_pct"] >= -12)
                & (full["avg_pos_good"] >= 12) & (full["avg_hold"] >= 15)
                & (full["avg_exp"] >= 70)]
    if len(hits) > 0:
        for _, r in hits.sort_values("ann_pct", ascending=False).head(20).iterrows():
            print(f"  ★ {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                  f"Cal={r['calmar']:6.3f}  PosG={r['avg_pos_good']:4.1f}  Hold={r['avg_hold']:4.1f}d  "
                  f"Exp={r['avg_exp']:4.0f}%  Churn={r['trades_yr']:4.0f}/yr", flush=True)
    else:
        print("  No configs hit all targets.", flush=True)

    # Gap score ranking
    print("\n" + "=" * 130, flush=True)
    print("CLOSEST TO TARGET (gap score — lower = better)", flush=True)
    print("=" * 130, flush=True)
    full["gap"] = full.apply(_score_row, axis=1)
    for _, r in full.sort_values("gap").head(25).iterrows():
        tag = "★" if r["gap"] == 0.0 else " "
        print(f"  {tag} {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"PosG={r['avg_pos_good']:4.1f}  Hold={r['avg_hold']:4.1f}d  "
              f"Exp={r['avg_exp']:4.0f}%  Cal={r['calmar']:6.3f}  "
              f"Churn={r['trades_yr']:4.0f}/yr  gap={r['gap']:.2f}", flush=True)

    # fill_on_exit delta analysis — compare fill vs no-fill configs
    print("\n" + "=" * 130, flush=True)
    print("FILL vs NO-FILL DELTA (Phase B — same allocator/RM, only fill_on_exit differs)", flush=True)
    print("=" * 130, flush=True)
    ref_row = full[full["config"] == "REF_gen32_nofill"]
    if len(ref_row) > 0:
        ref = ref_row.iloc[0]
        print(f"  REF (no fill):  Ann={ref['ann_pct']:5.1f}%  MDD={ref['mdd_pct']:6.1f}%  "
              f"PosG={ref['avg_pos_good']:4.1f}  Hold={ref['avg_hold']:4.1f}d  "
              f"Exp={ref['avg_exp']:4.0f}%", flush=True)
        phase_b = full[full["config"].str.startswith("B_")].sort_values("avg_exp", ascending=False)
        for _, r in phase_b.iterrows():
            d_ann = r["ann_pct"] - ref["ann_pct"]
            d_mdd = r["mdd_pct"] - ref["mdd_pct"]
            d_pos = r["avg_pos_good"] - ref["avg_pos_good"]
            d_exp = r["avg_exp"] - ref["avg_exp"]
            print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}% (Δ{d_ann:+.1f})  "
                  f"MDD={r['mdd_pct']:6.1f}% (Δ{d_mdd:+.1f})  "
                  f"PosG={r['avg_pos_good']:4.1f} (Δ{d_pos:+.1f})  "
                  f"Exp={r['avg_exp']:4.0f}% (Δ{d_exp:+.0f})", flush=True)

    # Phase summaries
    for phase, prefix, sort_col in [
        ("C: Reactive fill + flat alloc", "C_", "avg_exp"),
        ("D: Reactive fill + penalty box", "D_", "avg_exp"),
        ("E: Combined best", "E_", "ann_pct"),
    ]:
        phase_df = full[full["config"].str.startswith(prefix)].sort_values(sort_col, ascending=False)
        if len(phase_df) == 0:
            continue
        print(f"\n{'=' * 130}", flush=True)
        print(f"PHASE {phase} (top 15 by {sort_col})", flush=True)
        print("=" * 130, flush=True)
        for _, r in phase_df.head(15).iterrows():
            print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                  f"PosG={r['avg_pos_good']:4.1f}  Hold={r['avg_hold']:4.1f}d  "
                  f"Exp={r['avg_exp']:4.0f}%  Cal={r['calmar']:6.3f}  "
                  f"Churn={r['trades_yr']:4.0f}/yr", flush=True)


if __name__ == "__main__":
    main()
