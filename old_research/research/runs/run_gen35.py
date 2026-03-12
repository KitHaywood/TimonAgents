"""
run_gen35.py — Gen 35: Soft Trail + Reentry Sizing + Reactive Rebalance
=========================================================================
Objective: leverage the ExitSignal refactor to improve MDD, position count,
and exposure while preserving 22%+ Ann%.

Combines the proven winners from Gen34 sweeps:
  - Soft trail (trail_cooldown_days=0) — 34a sensitivity: +2pp MDD, +1-2 pos
  - use_reentry_sizing=True — ExitSignal feature (NOT YET TESTED)
  - Graduated re-entry multipliers (trail_reentry_mult, stop_reentry_mult)
  - fill_on_exit with conservative thresholds (34b: +10pp exposure)
  - Shorter penalty box for stops (34a: pb=7 sweet spot)
  - Relaxed size_mult_bad (34a: smb=0.65 efficient)

Phases:
  A: REF — Gen32 baseline + soft-trail-only baseline (ST1_g32 from sensitivity)
  B: Reentry sizing sweep — use_reentry_sizing × trail_reentry_mult × stop_reentry_mult
     Tests the core hypothesis: graduated re-entry sizing improves portfolio quality
  C: Soft trail + reentry + fill_on_exit — add reactive rebalance
  D: Soft trail + reentry + penalty box — asymmetric PB (0 for trails, N for stops)
  E: Combined best — soft trail + reentry + fill + pb + regime relaxation
  F: Robustness — best configs with Gen29 signal and wider RM

Scoring (tightened MDD target since soft trail makes -10% achievable):
  Primary:   Ann ≥ 22% AND MDD ≥ -10%
  Secondary: avg_pos_good ≥ 10, avg_hold ≥ 12d, avg_exp ≥ 75%
  Tertiary:  Calmar, churn (trades/yr)

Usage:
    SWEEP_WORKERS=6 python research/runs/run_gen35.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from allocator import build_allocator

from research.harness import SweepHarness
from research.components.presets import SIG_V3_BASE, SIG_G29, INITIAL_NAV
from research.components.signals import MomFilterSignalEngine
from research.components.risk import make_rm
from research.components.allocators import score_weighted
from research.components.scoring import SweepTargets


# ── Tightened targets for Gen35 ──────────────────────────────────────

GEN35_TARGETS = SweepTargets(
    ann_pct=22.0,
    ann_weight=3.0,
    mdd_pct=-10.0,       # tightened from -12% (soft trail makes this achievable)
    mdd_weight=2.0,
    avg_pos_good=10.0,   # relaxed from 12 (data shows 12 requires too much Ann sacrifice)
    pos_weight=1.5,
    avg_hold=12.0,        # relaxed from 15 (15d consistently requires too much Ann sacrifice)
    hold_weight=1.0,
    avg_exp=75.0,         # tightened from 70% (fill_on_exit makes this achievable)
    exp_weight=0.5,
)


# ── Config builder ─────────────────────────────────────────────────────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ══════════════════════════════════════════════════════════════════════
    # Gen32 allocator preset (concentrated — DO NOT flatten)
    # ══════════════════════════════════════════════════════════════════════
    G32_ALLOC = score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                               min_pos=10, invest=0.95)

    # ══════════════════════════════════════════════════════════════════════
    # PHASE A: REFERENCES
    # A1: Gen32 exact baseline (no soft trail, no reentry sizing)
    # A2: Soft trail only (trail_cooldown_days=0, proven from sensitivity)
    # ══════════════════════════════════════════════════════════════════════
    _add("A_ref_gen32", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=G32_ALLOC,
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
        trail_cooldown_days=-1,
        use_reentry_sizing=False,
        fill_on_exit=False, fill_threshold=0.10,
        stop_reentry_mult=0.5, trail_reentry_mult=0.8,
    ))

    _add("A_ref_softrail", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=G32_ALLOC,
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
        trail_cooldown_days=0,     # soft trail
        use_reentry_sizing=False,
        fill_on_exit=False, fill_threshold=0.10,
        stop_reentry_mult=0.5, trail_reentry_mult=0.8,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE B: Reentry sizing sweep
    # Core hypothesis: use_reentry_sizing=True with soft trail means
    # trail exits → immediate re-entry at reduced size → position stays
    # alive at lower risk. Stop exits → PB then re-entry at half size.
    #
    # Sweep: trail_reentry_mult × stop_reentry_mult × use_reentry_sizing
    # ══════════════════════════════════════════════════════════════════════
    for trm in [0.6, 0.7, 0.8, 0.9, 1.0]:
        for srm in [0.3, 0.5, 0.7]:
            label = f"B_trm{int(trm*100):03d}_srm{int(srm*100):03d}"
            _add(label, dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=G32_ALLOC,
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.50,
                rebalance_freq="weekly", pb=14,
                trail_cooldown_days=0,        # soft trail
                use_reentry_sizing=True,      # THE NEW FEATURE
                fill_on_exit=False, fill_threshold=0.10,
                stop_reentry_mult=srm,
                trail_reentry_mult=trm,
            ))

    # B_noreentry: soft trail but use_reentry_sizing=False (isolate the effect)
    _add("B_noreentry", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=G32_ALLOC,
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
        trail_cooldown_days=0,
        use_reentry_sizing=False,
        fill_on_exit=False, fill_threshold=0.10,
        stop_reentry_mult=0.5, trail_reentry_mult=0.8,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE C: Soft trail + reentry + fill_on_exit
    # fill_on_exit with Gen32 concentrated alloc was the best combo in 34b
    # (B_fill_t15: Ann=23.1%, Exp=80%). Test with reentry sizing.
    # ══════════════════════════════════════════════════════════════════════
    for ft in [0.10, 0.15]:
        for trm in [0.7, 0.8, 0.9]:
            label = f"C_fill{int(ft*100):02d}_trm{int(trm*100):03d}"
            _add(label, dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=G32_ALLOC,
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.50,
                rebalance_freq="weekly", pb=14,
                trail_cooldown_days=0,
                use_reentry_sizing=True,
                fill_on_exit=True, fill_threshold=ft,
                stop_reentry_mult=0.5,
                trail_reentry_mult=trm,
            ))

    # C without reentry sizing (isolate fill_on_exit + soft trail effect)
    for ft in [0.10, 0.15]:
        _add(f"C_fill{int(ft*100):02d}_noreentry", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=G32_ALLOC,
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=14,
            trail_cooldown_days=0,
            use_reentry_sizing=False,
            fill_on_exit=True, fill_threshold=ft,
            stop_reentry_mult=0.5, trail_reentry_mult=0.8,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE D: Asymmetric penalty box
    # ExitSignal gives per-category cooldowns. Trail gets cooldown=0,
    # stops get explicit PB. Test pb=5,7,10 for stops.
    # ══════════════════════════════════════════════════════════════════════
    for pb in [5, 7, 10]:
        for trm in [0.7, 0.8, 0.9]:
            label = f"D_pb{pb:02d}_trm{int(trm*100):03d}"
            _add(label, dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=G32_ALLOC,
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.50,
                rebalance_freq="weekly", pb=pb,
                trail_cooldown_days=0,
                use_reentry_sizing=True,
                fill_on_exit=False, fill_threshold=0.10,
                stop_reentry_mult=0.5,
                trail_reentry_mult=trm,
            ))

    # D without reentry sizing
    for pb in [5, 7, 10]:
        _add(f"D_pb{pb:02d}_noreentry", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=G32_ALLOC,
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=pb,
            trail_cooldown_days=0,
            use_reentry_sizing=False,
            fill_on_exit=False, fill_threshold=0.10,
            stop_reentry_mult=0.5, trail_reentry_mult=0.8,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE E: Combined best — soft trail + reentry + fill + pb + regime
    # Use the best individual results from B/C/D, combine with:
    #   - size_mult_bad=0.65 (from 34a: efficient exposure boost)
    #   - pb=7 (from sensitivity: best soft-trail combo)
    #   - fill_on_exit with threshold=0.10-0.15
    # ══════════════════════════════════════════════════════════════════════
    for smb in [0.50, 0.65]:
        for ft in [0.10, 0.15]:
            for trm in [0.7, 0.8, 0.9]:
                label = f"E_smb{int(smb*100):02d}_ft{int(ft*100):02d}_trm{int(trm*100):03d}"
                _add(label, dict(
                    mode="composite_v3", sig_weights=SIG_V3_BASE,
                    mom_thr=0.05, abs_pos=False,
                    alloc_cfg=G32_ALLOC,
                    stop=-0.04, hurdle=0.03, trail=-0.03,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=smb,
                    rebalance_freq="weekly", pb=7,
                    trail_cooldown_days=0,
                    use_reentry_sizing=True,
                    fill_on_exit=True, fill_threshold=ft,
                    stop_reentry_mult=0.5,
                    trail_reentry_mult=trm,
                ))

    # E with relaxed regime tightening (lreg from sensitivity: td=0.25, tb=0.12)
    for smb in [0.50, 0.65]:
        for trm in [0.7, 0.8, 0.9]:
            label = f"E_lreg_smb{int(smb*100):02d}_trm{int(trm*100):03d}"
            _add(label, dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=G32_ALLOC,
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.25, tighten_bad=0.12,
                size_mult_bad=smb,
                rebalance_freq="weekly", pb=7,
                trail_cooldown_days=0,
                use_reentry_sizing=True,
                fill_on_exit=True, fill_threshold=0.10,
                stop_reentry_mult=0.5,
                trail_reentry_mult=trm,
            ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE F: Robustness — best configs with Gen29 signal and wider RM
    # Tests whether the soft-trail+reentry combo is signal-agnostic.
    # ══════════════════════════════════════════════════════════════════════

    # F1: Gen29 signal (composite_ewlsr) — proven higher WR
    for trm in [0.7, 0.8, 0.9]:
        _add(f"F_g29_trm{int(trm*100):03d}", dict(
            mode="composite_ewlsr", sig_weights=SIG_G29,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=G32_ALLOC,
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=7,
            trail_cooldown_days=0,
            use_reentry_sizing=True,
            fill_on_exit=True, fill_threshold=0.10,
            stop_reentry_mult=0.5,
            trail_reentry_mult=trm,
        ))

    # F2: Wider RM (stop=-5%, trail=-4%) — tests if reentry sizing
    # can compensate for wider RM's hold improvement
    for trm in [0.7, 0.8, 0.9]:
        _add(f"F_wide_trm{int(trm*100):03d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=G32_ALLOC,
            stop=-0.05, hurdle=0.03, trail=-0.04,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.50,
            rebalance_freq="weekly", pb=7,
            trail_cooldown_days=0,
            use_reentry_sizing=True,
            fill_on_exit=True, fill_threshold=0.10,
            stop_reentry_mult=0.5,
            trail_reentry_mult=trm,
        ))

    # F3: Gen29 + relaxed regime (best Ann combo from sensitivity)
    for trm in [0.7, 0.8, 0.9]:
        _add(f"F_g29_lreg_trm{int(trm*100):03d}", dict(
            mode="composite_ewlsr", sig_weights=SIG_G29,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=G32_ALLOC,
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.25, tighten_bad=0.12,
            size_mult_bad=0.65,
            rebalance_freq="weekly", pb=7,
            trail_cooldown_days=0,
            use_reentry_sizing=True,
            fill_on_exit=True, fill_threshold=0.10,
            stop_reentry_mult=0.5,
            trail_reentry_mult=trm,
        ))

    # F4: References for F — same configs WITHOUT reentry sizing
    _add("F_g29_noreentry", dict(
        mode="composite_ewlsr", sig_weights=SIG_G29,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=G32_ALLOC,
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=7,
        trail_cooldown_days=0,
        use_reentry_sizing=False,
        fill_on_exit=True, fill_threshold=0.10,
        stop_reentry_mult=0.5, trail_reentry_mult=0.8,
    ))

    _add("F_wide_noreentry", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=G32_ALLOC,
        stop=-0.05, hurdle=0.03, trail=-0.04,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=7,
        trail_cooldown_days=0,
        use_reentry_sizing=False,
        fill_on_exit=True, fill_threshold=0.10,
        stop_reentry_mult=0.5, trail_reentry_mult=0.8,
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
            trail_cooldown_days=cfg["trail_cooldown_days"],
            stop_reentry_mult=cfg["stop_reentry_mult"],
            trail_reentry_mult=cfg["trail_reentry_mult"],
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
        penalty_box_exclude_trails=False,
        use_reentry_sizing=cfg.get("use_reentry_sizing", False),
        fill_on_exit=cfg.get("fill_on_exit", False),
        fill_on_exit_threshold=cfg.get("fill_threshold", 0.05),
    )


# ── Main ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    harness = SweepHarness(
        name="Gen 35: Soft Trail + Reentry Sizing + Reactive Rebalance",
        build_configs=build_configs,
        make_engine=make_engine,
        csv_prefix="gen35_softrail_reentry",
        targets=GEN35_TARGETS,
        phase_summaries=[
            ("A: References (Gen32 + soft trail baseline)", "A_", "ann_pct"),
            ("B: Reentry sizing sweep (trail_reentry × stop_reentry)", "B_", "ann_pct"),
            ("C: Soft trail + reentry + fill_on_exit", "C_", "ann_pct"),
            ("D: Asymmetric PB (0 trail, N stop)", "D_", "ann_pct"),
            ("E: Combined best (fill + pb7 + regime)", "E_", "ann_pct"),
            ("F: Robustness (Gen29 signal + wider RM)", "F_", "ann_pct"),
        ],
    )
    harness.run()
