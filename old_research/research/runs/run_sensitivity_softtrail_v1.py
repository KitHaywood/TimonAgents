"""
run_sensitivity_softtrail_v1.py — Factor Sweep: Soft Trail (50% trim vs full exit)
===================================================================================
Measures the impact of partial trail exits (trim 50%, keep 50% running) vs the
standard full trail exit, crossed with trail cooldown behaviour (standard penalty
box vs soft trail — immediate re-entry allowed after trail).

Factor matrix (4 trail modes × N base configs):
  REF:  trail_trim_pct=1.0, trail_cooldown_days=-1   (Gen32 baseline: full exit, standard PB)
  ST1:  trail_trim_pct=1.0, trail_cooldown_days=0    (full exit, no PB on trail — "soft trail")
  ST2:  trail_trim_pct=0.5, trail_cooldown_days=-1   (50% trim, standard PB on second exit)
  ST3:  trail_trim_pct=0.5, trail_cooldown_days=0    (50% trim, no PB on any trail exit)

Base configs span the Gen32 champion neighbourhood: allocator concentration,
stop/trail levels, regime tightening, and penalty box duration.

Answers:
  - Does 50% trim systematically improve Ann%, Sharpe, Calmar vs full exit?
  - Does soft trail (no PB on trail) compound the benefit or hurt?
  - Are there configs where trim helps but soft trail hurts (or vice versa)?

Usage:
    SWEEP_WORKERS=6 python research/runs/run_sensitivity_softtrail_v1.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from allocator import build_allocator

from research.harness import SweepHarness
from research.components.presets import SIG_V3_BASE, INITIAL_NAV
from research.components.signals import MomFilterSignalEngine
from research.components.risk import make_rm
from research.components.allocators import score_weighted


# ── Trail mode definitions ────────────────────────────────────────────

TRAIL_MODES = [
    # (label_prefix, trail_trim_pct, trail_cooldown_days, description)
    ("REF",  1.0, -1, "full exit, standard PB"),
    ("ST1",  1.0,  0, "full exit, no PB on trail (soft trail)"),
    ("ST2",  0.5, -1, "50% trim, standard PB on 2nd exit"),
    ("ST3",  0.5,  0, "50% trim + soft trail (no PB on trail)"),
]


# ── Base config neighbourhood (Gen32 champion ±1 step) ────────────────

def _base_configs():
    """
    Gen32 champion neighbourhood — compact grid of the most impactful params.
    Each entry is (label_suffix, config_overrides).
    """
    bases = []

    # Gen32 exact champion
    bases.append(("g32", dict(
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50, pb=14,
    )))

    # Tighter stop/trail
    bases.append(("tight", dict(
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.03, hurdle=0.03, trail=-0.025,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50, pb=14,
    )))

    # Wider stop/trail
    bases.append(("wide", dict(
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.05, hurdle=0.03, trail=-0.04,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50, pb=14,
    )))

    # Lower concentration (flatter allocation)
    bases.append(("flat", dict(
        alloc_cfg=score_weighted(conc=1.25, vol_blend=0.2, max_position_pct=0.10,
                                min_pos=14, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50, pb=14,
    )))

    # Reduced regime tightening
    bases.append(("lreg", dict(
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.25, tighten_bad=0.12,
        size_mult_bad=0.65, pb=14,
    )))

    # Short penalty box
    bases.append(("pb7", dict(
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50, pb=7,
    )))

    # Long penalty box
    bases.append(("pb21", dict(
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50, pb=21,
    )))

    # Wider RM + flatter allocation (gen34a F-direction)
    bases.append(("fwide", dict(
        alloc_cfg=score_weighted(conc=1.25, vol_blend=0.2, max_position_pct=0.10,
                                min_pos=14, invest=0.95),
        stop=-0.06, hurdle=0.04, trail=-0.04,
        tighten_deg=0.25, tighten_bad=0.12,
        size_mult_bad=0.65, pb=7,
    )))

    return bases


# ── Config builder (4 trail modes × 8 base configs = 32 configs) ──────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    bases = _base_configs()

    for mode_prefix, trim_pct, cooldown, _desc in TRAIL_MODES:
        for base_label, base_cfg in bases:
            label = f"{mode_prefix}_{base_label}"
            cfg = dict(
                mode="composite_v3",
                sig_weights=SIG_V3_BASE,
                mom_thr=0.05,
                abs_pos=False,
                rebalance_freq="weekly",
                # Base config params
                alloc_cfg=base_cfg["alloc_cfg"],
                stop=base_cfg["stop"],
                hurdle=base_cfg["hurdle"],
                trail=base_cfg["trail"],
                tighten_deg=base_cfg["tighten_deg"],
                tighten_bad=base_cfg["tighten_bad"],
                size_mult_bad=base_cfg["size_mult_bad"],
                pb=base_cfg["pb"],
                # Trail mode params (the factor being tested)
                trail_trim_pct=trim_pct,
                trail_cooldown_days=cooldown,
            )
            _add(label, cfg)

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
            trail_trim_pct=cfg["trail_trim_pct"],           # 1.0 or 0.5
            trail_cooldown_days=cfg["trail_cooldown_days"],  # -1 or 0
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
        penalty_box_exclude_trails=False,     # legacy — trail_cooldown_days handles this
        use_reentry_sizing=False,             # not tested in this sweep
    )


# ── Main ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    harness = SweepHarness(
        name="Soft Trail: 50% trim vs full exit × trail cooldown",
        build_configs=build_configs,
        make_engine=make_engine,
        csv_prefix="sensitivity_softtrail_v1",
        phase_summaries=[
            ("REF: Full exit + standard PB (baseline)", "REF_", "ann_pct"),
            ("ST1: Full exit + soft trail (no PB)",     "ST1_", "ann_pct"),
            ("ST2: 50% trim + standard PB",             "ST2_", "ann_pct"),
            ("ST3: 50% trim + soft trail (no PB)",      "ST3_", "ann_pct"),
        ],
    )
    harness.run()
