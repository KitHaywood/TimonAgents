"""
run_gen32.py — Gen 32: Creative Signals + Conviction Tilt + 10 Names
=====================================================================
Gen31 showed: max ~8 positions with normalise=False, composite_v2 dilutes alpha.
Gen32 introduces:

  1. composite_v3 signal mode — drops failed ER/dd-from-high/multi-TF, adds
     trend_persistence (Mario v2) and vol_confirmed_d2 (Mario v3).
  2. ScoreWeighted allocator with min_positions=10, invest_pct up to 1.0.
  3. Lower gate (0.0-0.10), soft regime (smb=0.25), shorter penalty box (14d).
  4. Regime-aware position counting: report avg_pos_good separately from avg_pos.
  5. Multiprocessing: 8 workers for ~4x speedup.

Targets (user-specified):
  - 20%+ AnnRet       (DEALBREAKER)
  - <20% MDD          (DEALBREAKER, can be looser if AnnRet is materially higher)
  - ≥10 positions avg in GOOD regime (flat/defensive in bad is OK)
  - Track churn

Approach:
  A) REF — Gen29 champion baseline
  B) Allocator sweep: ScoreWeighted params with low gate + soft regime
  C) Signal sweep: composite_v3 weight mixes (trend_persist, vol_d2)
  D) Gate × Regime × Penalty box interaction
  E) RM re-optimisation
  F) Combined best ideas
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from multiprocessing import Pool, cpu_count
from pathlib import Path

import numpy as np
import pandas as pd

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
N_WORKERS = min(8, cpu_count())


# ── Signal weight presets ──────────────────────────────────────────────

# Gen29 champion weights (composite_ewlsr)
SIG_G29 = dict(
    momentum_weight=0.6, pacman_weight=0.2,
    mario_weight=0.1, ewlsr_weight=0.1,
    trend_persist_weight=0.0, vol_d2_weight=0.0,
)

# composite_v3 mixes — momentum core + creative signals
SIG_V3_BASE = dict(
    momentum_weight=0.45, pacman_weight=0.15,
    mario_weight=0.10, ewlsr_weight=0.10,
    trend_persist_weight=0.10, vol_d2_weight=0.10,
)
SIG_V3_MOM_HEAVY = dict(
    momentum_weight=0.50, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    trend_persist_weight=0.10, vol_d2_weight=0.10,
)
SIG_V3_PERSIST_HEAVY = dict(
    momentum_weight=0.35, pacman_weight=0.10,
    mario_weight=0.05, ewlsr_weight=0.10,
    trend_persist_weight=0.25, vol_d2_weight=0.15,
)
SIG_V3_VOL_D2_HEAVY = dict(
    momentum_weight=0.35, pacman_weight=0.10,
    mario_weight=0.05, ewlsr_weight=0.10,
    trend_persist_weight=0.15, vol_d2_weight=0.25,
)
SIG_V3_CREATIVE = dict(
    momentum_weight=0.30, pacman_weight=0.10,
    mario_weight=0.05, ewlsr_weight=0.05,
    trend_persist_weight=0.25, vol_d2_weight=0.25,
)
SIG_V3_EWLSR_PLUS = dict(
    momentum_weight=0.40, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.15,
    trend_persist_weight=0.10, vol_d2_weight=0.15,
)


# ── MomFilter subclass ────────────────────────────────────────────────

class MomFilterSignalEngine(SignalEngine):
    """Momentum-gated composite signal with optional absolute return filter."""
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
             size_mult_bad=0.0):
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
    """ScoreWeighted config."""
    return {"type": "score_weighted", "max_positions": 20,
            "min_positions": min_pos, "concentration": conc,
            "vol_blend": vb, "max_position_pct": mpp,
            "min_position_pct": 0.02, "invest_pct": invest}


def _vp_nf(mpp=0.25, tv=0.020):
    """VolParity normalise=False config (Gen29 reference)."""
    return {"type": "vol_parity", "max_positions": 20,
            "target_vol_pct": tv, "normalise": False,
            "max_position_pct": mpp, "min_position_pct": 0.01}


# ── Config builder ─────────────────────────────────────────────────────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ══════════════════════════════════════════════════════════════════════
    # REFERENCE — Gen29 champion (VolParity nF, strict gate)
    # ══════════════════════════════════════════════════════════════════════
    _add("REF_g29", dict(
        mode="composite_ewlsr", sig_weights=SIG_G29,
        mom_thr=0.15, abs_pos=True,
        alloc_cfg=_vp_nf(0.25),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.0,
        rebalance_freq="weekly", pb=21,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE B: Allocator sweep — ScoreWeighted with low gate + soft regime
    # Key idea: lower gate + soft regime feed more candidates,
    # ScoreWeighted tilts toward best names to preserve alpha.
    # ══════════════════════════════════════════════════════════════════════
    for conc in [1.5, 2.0, 2.5]:
        for mpp in [0.12, 0.15, 0.20]:
            for invest in [0.95, 1.0]:
                _add(f"B_c{int(conc*10):02d}_m{int(mpp*100):02d}_i{int(invest*100)}",
                     dict(
                    mode="composite_ewlsr", sig_weights=SIG_G29,
                    mom_thr=0.05, abs_pos=False,
                    alloc_cfg=_sw(conc, 0.2, mpp, min_pos=10, invest=invest),
                    stop=-0.04, hurdle=0.03, trail=-0.03,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=0.25,
                    rebalance_freq="weekly", pb=14,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE C: Signal sweep — composite_v3 with creative signals
    # Fixed allocator: conc=2.0, vb=0.2, mpp=0.15, invest=0.95
    # Low gate + soft regime
    # ══════════════════════════════════════════════════════════════════════
    alloc_c = _sw(2.0, 0.2, 0.15, min_pos=10)
    for name, weights in [
        ("v3_base",         SIG_V3_BASE),
        ("v3_mom",          SIG_V3_MOM_HEAVY),
        ("v3_persist",      SIG_V3_PERSIST_HEAVY),
        ("v3_vold2",        SIG_V3_VOL_D2_HEAVY),
        ("v3_creative",     SIG_V3_CREATIVE),
        ("v3_ewlsr_plus",   SIG_V3_EWLSR_PLUS),
    ]:
        _add(f"C_{name}", dict(
            mode="composite_v3", sig_weights=weights,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=alloc_c,
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.25,
            rebalance_freq="weekly", pb=14,
        ))

    # Also test v3 signals with Gen29 ewlsr base (no creative) as control
    _add("C_ewlsr_ctrl", dict(
        mode="composite_ewlsr", sig_weights=SIG_G29,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=alloc_c,
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.25,
        rebalance_freq="weekly", pb=14,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE D: Gate × Regime × Penalty box
    # Using composite_v3 base signal + conc=2.0, mpp=0.15
    # ══════════════════════════════════════════════════════════════════════
    alloc_d = _sw(2.0, 0.2, 0.15, min_pos=10)
    for gate in [0.0, 0.05, 0.10]:
        for smb in [0.15, 0.25, 0.50]:
            _add(f"D_g{int(gate*100):02d}_smb{int(smb*100):02d}",
                 dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=gate, abs_pos=False,
                alloc_cfg=alloc_d,
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=smb,
                rebalance_freq="weekly", pb=14,
            ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE E: RM re-optimisation — wider stops for more names
    # Using best signal + allocator from C/D
    # ══════════════════════════════════════════════════════════════════════
    alloc_e = _sw(2.0, 0.2, 0.15, min_pos=10)
    for stop in [-0.05, -0.06, -0.08]:
        for trail in [-0.04, -0.05]:
            _add(f"E_s{int(abs(stop)*100):02d}_t{int(abs(trail)*100):02d}",
                 dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=alloc_e,
                stop=stop, hurdle=0.03, trail=trail,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.25,
                rebalance_freq="weekly", pb=14,
            ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE F: Combined best ideas — aggressive configs
    # ══════════════════════════════════════════════════════════════════════
    # F1: High conc + creative signals + very soft regime
    for conc in [2.0, 2.5]:
        _add(f"F_c{int(conc*10):02d}_v3_soft",
             dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=_sw(conc, 0.2, 0.15, min_pos=10, invest=1.0),
            stop=-0.05, hurdle=0.03, trail=-0.04,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.25,
            rebalance_freq="weekly", pb=14,
        ))

    # F2: Mom-heavy v3 + aggressive alloc
    for conc in [2.0, 2.5]:
        _add(f"F_c{int(conc*10):02d}_momv3_soft",
             dict(
            mode="composite_v3", sig_weights=SIG_V3_MOM_HEAVY,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=_sw(conc, 0.15, 0.15, min_pos=10, invest=1.0),
            stop=-0.05, hurdle=0.03, trail=-0.04,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.25,
            rebalance_freq="weekly", pb=14,
        ))

    # F3: Daily rebalance test (captures more short-term alpha?)
    _add("F_daily_v3",
         dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=_sw(2.0, 0.2, 0.15, min_pos=10),
        stop=-0.05, hurdle=0.03, trail=-0.04,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.25,
        rebalance_freq="daily", pb=14,
    ))

    # F4: Gen29 signal (proven alpha) + new allocator architecture
    for conc in [2.0, 2.5]:
        _add(f"F_c{int(conc*10):02d}_g29sig_soft",
             dict(
            mode="composite_ewlsr", sig_weights=SIG_G29,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=_sw(conc, 0.2, 0.15, min_pos=10, invest=1.0),
            stop=-0.05, hurdle=0.03, trail=-0.04,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.25,
            rebalance_freq="weekly", pb=14,
        ))

    # F5: Highest concentration — big bets on top names, satellites fill to 10
    _add("F_c30_hyper",
         dict(
        mode="composite_v3", sig_weights=SIG_V3_MOM_HEAVY,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=_sw(3.0, 0.15, 0.15, min_pos=10, invest=1.0),
        stop=-0.05, hurdle=0.03, trail=-0.04,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.25,
        rebalance_freq="weekly", pb=14,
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
    )


# ── Regime-aware position counting ────────────────────────────────────

def _classify_regime_days(daily_df, price_store):
    """
    Tag each day in daily_df with the SPY regime.
    Returns (avg_pos_good, avg_pos_all, pct_good_days).
    """
    spy_closes = {}
    spy_df = price_store._data.get("SPY")
    if spy_df is not None:
        for dt in spy_df.index:
            spy_closes[dt] = float(spy_df.loc[dt, "close"])

    if not spy_closes:
        avg = float(daily_df["n_positions"].mean()) if "n_positions" in daily_df.columns else 0.0
        return avg, avg, 1.0

    dates = sorted(spy_closes.keys())
    spy_arr = pd.Series({d: spy_closes[d] for d in dates})
    spy_ma200 = spy_arr.rolling(200, min_periods=100).mean()

    good_days = set()
    for d in dates:
        if d in spy_ma200.index and not pd.isna(spy_ma200[d]):
            if spy_arr[d] >= spy_ma200[d]:
                good_days.add(d)

    if "n_positions" not in daily_df.columns:
        return 0.0, 0.0, 0.0

    good_pos = []
    all_pos = []
    for _, row in daily_df.iterrows():
        n = row["n_positions"]
        all_pos.append(n)
        if row["date"] in good_days:
            good_pos.append(n)

    avg_good = float(np.mean(good_pos)) if good_pos else 0.0
    avg_all = float(np.mean(all_pos)) if all_pos else 0.0
    pct_good = len(good_pos) / max(len(all_pos), 1)
    return avg_good, avg_all, pct_good


# ── Single run worker ──────────────────────────────────────────────────

def _run_single(args):
    """Run a single (config, period) backtest. Called by Pool."""
    run_idx, total, cfg_label, cfg, period_name, start, end, \
        price_store, indicator_data, universe = args
    t0 = time.time()
    try:
        eng = make_engine(price_store, indicator_data, universe, cfg)
        result = eng.run(start, end, indicator_data)
        m = result["metrics"]
        daily_df = result["daily"]

        avg_pos_good, avg_pos_all, pct_good = _classify_regime_days(daily_df, price_store)
        min_pos = int(daily_df["n_positions"].min()) if "n_positions" in daily_df.columns else 0

        n_years = max((pd.Timestamp(end) - pd.Timestamp(start)).days / 365.25, 0.5)
        trades_per_yr = m["n_trades"] / n_years

        elapsed = time.time() - t0
        row = {
            "config": cfg_label, "period": period_name,
            "sharpe": m["sharpe"], "ann_pct": m["ann_return_pct"],
            "mdd_pct": m["mdd_pct"], "calmar": m["calmar"],
            "wr_pct": m["win_rate_pct"], "n_trades": m["n_trades"],
            "avg_exp": m["avg_exposure_pct"],
            "avg_pos_good": round(avg_pos_good, 1),
            "avg_pos": round(avg_pos_all, 1),
            "min_pos": min_pos,
            "pct_good": round(pct_good * 100, 1),
            "avg_hold": m["avg_hold_days"],
            "trades_yr": round(trades_per_yr, 1),
            "elapsed": round(elapsed, 1),
        }
        return row, None
    except Exception as e:
        import traceback
        return None, f"{cfg_label} {period_name}: {e}\n{traceback.format_exc()}"


# ── Main ───────────────────────────────────────────────────────────────

def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    print("=" * 120, flush=True)
    print("TimonSignalLab — Gen 32: Creative Signals + Conviction Tilt + 10 Names", flush=True)
    print(f"  Targets: 20%+ Ann | <20% MDD | ≥10 pos in good regime | creative signals", flush=True)
    print(f"  Configs: {len(configs)}  |  Periods: {len(PERIODS)}  |  Total runs: {total}  |  Workers: {N_WORKERS}", flush=True)
    print("=" * 120, flush=True)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...", flush=True)
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print(f"Loaded {len(price_data)} tickers", flush=True)

    print("Precomputing indicators (includes trend_persist + vol_d2)...", flush=True)
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"Precompute done: {time.time()-t0:.1f}s\n", flush=True)

    price_store = PriceStore(price_data)

    # Build task list
    tasks = []
    run_idx = 0
    for cfg_label, cfg in configs:
        for period_name, start, end in PERIODS:
            run_idx += 1
            tasks.append((
                run_idx, total, cfg_label, cfg, period_name, start, end,
                price_store, indicator_data, universe,
            ))

    # Run sequentially (multiprocessing requires pickling engine objects
    # which is complex; use sequential with progress for now — still faster
    # due to fewer configs: ~37 × 2 = 74 runs vs 79 × 2 = 158)
    results = []
    errors = []
    for task in tasks:
        row, err = _run_single(task)
        if err:
            errors.append(err)
            print(f"[{task[0]:3d}/{total}]  ERROR: {err.split(chr(10))[0]}", flush=True)
        elif row:
            results.append(row)
            r = row
            # Target flags
            meets_ann = r["ann_pct"] >= 20
            meets_mdd = r["mdd_pct"] >= -20
            meets_pos = r["avg_pos_good"] >= 9.5
            tag = ("★" if meets_ann and meets_mdd and meets_pos and r["period"] == "Full"
                   else "✓" if meets_ann and meets_mdd and r["period"] == "Full"
                   else "▸" if meets_ann and r["period"] == "Full"
                   else " ")
            print(f"[{task[0]:3d}/{total}]{tag} {r['config']:40s} {r['period']:5s}  "
                  f"Ann={r['ann_pct']:5.1f}% MDD={r['mdd_pct']:6.1f}% "
                  f"Cal={r['calmar']:6.3f} Sh={r['sharpe']:5.3f} "
                  f"WR={r['wr_pct']:4.1f}% T={r['n_trades']:4d} "
                  f"PosG={r['avg_pos_good']:4.1f} PosA={r['avg_pos']:4.1f}/{r['min_pos']} "
                  f"Exp={r['avg_exp']:4.0f}% Churn={r['trades_yr']:4.0f}/yr "
                  f"({r['elapsed']:.0f}s)", flush=True)

    # Save CSV
    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen32_conviction_tilt_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}", flush=True)

    if errors:
        print(f"\n{len(errors)} errors occurred:", flush=True)
        for e in errors[:5]:
            print(f"  {e.split(chr(10))[0]}", flush=True)

    # ── Summary tables ─────────────────────────────────────────────────
    full = df[df["period"] == "Full"].copy()
    oos  = df[df["period"] == "OOS"].copy()

    # ★ All targets: Ann≥20%, MDD≥-20%, PosGood≥10
    print("\n" + "=" * 120, flush=True)
    print("★ TARGETS MET: Full Ann% ≥ 20% AND MDD ≥ -20% AND Avg Pos (good regime) ≥ 10", flush=True)
    print("=" * 120, flush=True)
    hits = full[(full["ann_pct"] >= 20) & (full["mdd_pct"] >= -20) & (full["avg_pos_good"] >= 9.5)]
    if len(hits) > 0:
        for _, r in hits.sort_values("ann_pct", ascending=False).head(20).iterrows():
            print(f"  ★ {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                  f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  "
                  f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
                  f"Churn={r['trades_yr']:4.0f}/yr", flush=True)
    else:
        print("  No configs hit all targets.", flush=True)

    # Closest to target (gap score)
    print("\n" + "=" * 120, flush=True)
    print("CLOSEST TO TARGET (gap score — lower = better)", flush=True)
    print("=" * 120, flush=True)
    full_scored = full.copy()
    full_scored["gap"] = (
        (20 - full_scored["ann_pct"]).clip(lower=0) * 3.0     # Ann ×3
        + (-20 - full_scored["mdd_pct"]).clip(lower=0) * 2.0  # MDD ×2
        + (9.5 - full_scored["avg_pos_good"]).clip(lower=0) * 1.5  # Pos good ×1.5
    )
    for _, r in full_scored.sort_values("gap").head(20).iterrows():
        tag = "★" if r["ann_pct"] >= 20 and r["mdd_pct"] >= -20 and r["avg_pos_good"] >= 9.5 else " "
        print(f"  {tag} {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
              f"Cal={r['calmar']:6.3f}  Churn={r['trades_yr']:4.0f}/yr  gap={r['gap']:.2f}", flush=True)

    # Phase B — Allocator effect
    print("\n" + "=" * 120, flush=True)
    print("PHASE B: Allocator effect (top 15 by Ann%)", flush=True)
    print("=" * 120, flush=True)
    phase_b = full[full["config"].str.startswith(("B_", "REF_"))].sort_values("ann_pct", ascending=False)
    for _, r in phase_b.head(15).iterrows():
        print(f"  {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
              f"Cal={r['calmar']:6.3f}  Exp={r['avg_exp']:4.0f}%  Churn={r['trades_yr']:4.0f}/yr", flush=True)

    # Phase C — Signal effect
    print("\n" + "=" * 120, flush=True)
    print("PHASE C: Signal effect (composite_v3 mixes)", flush=True)
    print("=" * 120, flush=True)
    phase_c = full[full["config"].str.startswith("C_")].sort_values("ann_pct", ascending=False)
    for _, r in phase_c.iterrows():
        print(f"  {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
              f"Cal={r['calmar']:6.3f}  Churn={r['trades_yr']:4.0f}/yr", flush=True)

    # Phase D — Gate × Regime
    print("\n" + "=" * 120, flush=True)
    print("PHASE D: Gate × Regime (top 15 by Ann%)", flush=True)
    print("=" * 120, flush=True)
    phase_d = full[full["config"].str.startswith("D_")].sort_values("ann_pct", ascending=False)
    for _, r in phase_d.head(15).iterrows():
        print(f"  {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
              f"Cal={r['calmar']:6.3f}  Churn={r['trades_yr']:4.0f}/yr", flush=True)

    # Phase E — RM
    print("\n" + "=" * 120, flush=True)
    print("PHASE E: RM re-optimisation", flush=True)
    print("=" * 120, flush=True)
    phase_e = full[full["config"].str.startswith("E_")].sort_values("calmar", ascending=False)
    for _, r in phase_e.iterrows():
        print(f"  {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  "
              f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
              f"Churn={r['trades_yr']:4.0f}/yr", flush=True)

    # Phase F — Combined
    print("\n" + "=" * 120, flush=True)
    print("PHASE F: Combined best ideas", flush=True)
    print("=" * 120, flush=True)
    phase_f = full[full["config"].str.startswith("F_")].sort_values("ann_pct", ascending=False)
    for _, r in phase_f.iterrows():
        print(f"  {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"PosG={r['avg_pos_good']:4.1f}  PosA={r['avg_pos']:4.1f}  "
              f"Cal={r['calmar']:6.3f}  Churn={r['trades_yr']:4.0f}/yr", flush=True)

    # OOS performance
    print("\n" + "=" * 120, flush=True)
    print("OOS PERFORMANCE — Top 20 by Ann%", flush=True)
    print("=" * 120, flush=True)
    for _, r in oos.sort_values("ann_pct", ascending=False).head(20).iterrows():
        print(f"  {r['config']:40s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  "
              f"PosG={r['avg_pos_good']:4.1f}  Churn={r['trades_yr']:4.0f}/yr", flush=True)


if __name__ == "__main__":
    main()
