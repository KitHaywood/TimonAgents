"""
run_sensitivity_universe_v1.py — Factor Sweep: Universe V1 (add VXX, drop IAU)
================================================================================
First sensitivity sweep. Runs the Gen32 champion neighbourhood with both
the production universe (baseline) and the V1 variant (VXX replaces IAU).

Answers: does adding VXX and removing IAU systematically shift performance?
Which configs improve, which degrade, which metrics shift?

Usage:
    SWEEP_WORKERS=6 python research/runs/run_sensitivity_universe_v1.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from allocator import build_allocator

from research.sensitivity import FactorSweep
from research.components.presets import SIG_V3_BASE, SIG_G29, INITIAL_NAV
from research.components.signals import MomFilterSignalEngine
from research.components.risk import make_rm
from research.components.allocators import score_weighted
from research.components.universes import baseline_universe, universe_v1_vxx


# ── Coarse grid: Gen32 champion neighbourhood ─────────────────────────

def build_coarse_grid():
    """
    A coarse grid around the Gen32 champion — ±1-2 steps on major params.
    ~25 configs — enough to detect systematic shifts, fast enough to run
    in ~10 minutes.
    """
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # Gen32 champion exact
    _add("G32_exact", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
    ))

    # Allocator variants (concentration)
    for conc in [1.0, 1.5, 2.5]:
        _add(f"alloc_c{int(conc*100):03d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(conc=conc, vol_blend=0.2, max_position_pct=0.15,
                                    min_pos=10, invest=0.95),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=14,
        ))

    # RM variants (stop/trail)
    for stop, trail in [(-0.03, -0.025), (-0.05, -0.04), (-0.06, -0.05)]:
        _add(f"rm_s{int(abs(stop)*100):02d}_t{int(abs(trail)*100):03d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                    min_pos=10, invest=0.95),
            stop=stop, hurdle=0.03, trail=trail,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=14,
        ))

    # Regime variants
    for smb in [0.25, 0.75, 1.0]:
        _add(f"regime_smb{int(smb*100):03d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                    min_pos=10, invest=0.95),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=smb,
            rebalance_freq="weekly", pb=14,
        ))

    # Gate variants
    for gate in [0.00, 0.10, 0.15]:
        _add(f"gate_{int(gate*100):02d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=gate, abs_pos=False,
            alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                    min_pos=10, invest=0.95),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=14,
        ))

    # Signal mode variant (G29 weights)
    _add("sig_g29", dict(
        mode="composite_ewlsr", sig_weights=SIG_G29,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
    ))

    # Flat allocator + wide RM (from gen34a F-phase direction)
    _add("flat_wide", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=1.25, vol_blend=0.2, max_position_pct=0.10,
                                min_pos=14, invest=0.95),
        stop=-0.06, hurdle=0.04, trail=-0.04,
        tighten_deg=0.25, tighten_bad=0.12,
        size_mult_bad=0.65,
        rebalance_freq="weekly", pb=7,
    ))

    # Penalty box variants
    for pb in [7, 21]:
        _add(f"pb_{pb:02d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                    min_pos=10, invest=0.95),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=pb,
        ))

    return configs


# ── Engine builder ─────────────────────────────────────────────────────

def make_engine(price_store, indicator_data, universe, cfg):
    from engine import BacktestEngine
    sig_eng = MomFilterSignalEngine(
        indicator_data=indicator_data,
        min_mom_threshold=cfg["mom_thr"],
        require_abs_positive=cfg.get("abs_pos", False),
        mode=cfg["mode"],
        momentum_lookback=252,
        momentum_skip=21,
        ewlsr_col="ewlsr_w10_l01",
        **cfg["sig_weights"],
    )
    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=make_rm(
            stop=cfg["stop"],
            hurdle=cfg["hurdle"],
            trail=cfg["trail"],
            tighten_deg=cfg["tighten_deg"],
            tighten_bad=cfg["tighten_bad"],
            size_mult_bad=cfg["size_mult_bad"],
            trail_trim_pct=1.0,              # full exit (no partial trim)
            trail_cooldown_days=-1,           # defer to engine penalty_box_days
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
        penalty_box_days=cfg.get("pb", 14),
        penalty_box_exclude_trails=False,     # legacy flag, use trail_cooldown_days instead
        use_reentry_sizing=False,             # opt-in graduated re-entry sizing
    )


# ── Main ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sweep = FactorSweep(
        name="Universe V1: add VXX, drop IAU",
        make_engine=make_engine,
        coarse_grid=build_coarse_grid(),
        baseline_universe=baseline_universe(),
        variant_universe=universe_v1_vxx(),
        baseline_tag="prod",
        variant_tag="v1_vxx",
        csv_prefix="sensitivity_universe_v1",
    )
    sweep.run()
