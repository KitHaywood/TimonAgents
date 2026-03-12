"""
run_gen34a_v2.py — Gen 34A: Allocator Flattening + RM Softening
================================================================
REFACTORED to use the research harness. Identical configs to run_gen34a.py.

Objective: increase avg holding count from ~8 → ~14, stabilise holding time,
maintain 30-90% exposure (avg ~80%), position sizes 5-10%, while preserving
23% Ann / -10% MDD performance.

Approach — pure parameter tuning (no engine changes):
  Phase A: REF — Gen32 champion baseline
  Phase B: Lower concentration (1.0-1.5) + higher min_positions (12-16)
  Phase C: Wider RM stops (-5% to -7%) + wider trails (-4% to -5%)
  Phase D: Lower regime tightening
  Phase E: Penalty box reduction (7-10d vs 14d)
  Phase F: Combined best ideas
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


# ── Config builder ─────────────────────────────────────────────────────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ═══ PHASE A: REFERENCE — Gen32 champion baseline ═══
    _add("REF_gen32", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15, min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
    ))

    # ═══ PHASE B: Allocator flattening ═══
    for conc in [1.0, 1.25, 1.5]:
        for min_pos in [12, 14, 16]:
            for mpp in [0.08, 0.10, 0.12]:
                _add(f"B_c{int(conc*100):03d}_mp{min_pos}_mpp{int(mpp*100):02d}",
                     dict(
                    mode="composite_v3", sig_weights=SIG_V3_BASE,
                    mom_thr=0.05, abs_pos=False,
                    alloc_cfg=score_weighted(conc=conc, vol_blend=0.2, max_position_pct=mpp,
                                            min_pos=min_pos, invest=0.95),
                    stop=-0.04, hurdle=0.03, trail=-0.03,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=0.50,
                    rebalance_freq="weekly", pb=14,
                ))

    # ═══ PHASE C: RM softening ═══
    alloc_c = score_weighted(conc=1.5, vol_blend=0.2, max_position_pct=0.10, min_pos=14, invest=0.95)
    for stop in [-0.05, -0.06, -0.07]:
        for trail in [-0.04, -0.05]:
            for hurdle in [0.03, 0.04, 0.05]:
                _add(f"C_s{int(abs(stop)*100):02d}_t{int(abs(trail)*100):02d}_h{int(hurdle*100):02d}",
                     dict(
                    mode="composite_v3", sig_weights=SIG_V3_BASE,
                    mom_thr=0.05, abs_pos=False,
                    alloc_cfg=alloc_c,
                    stop=stop, hurdle=hurdle, trail=trail,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=0.50,
                    rebalance_freq="weekly", pb=14,
                ))

    # ═══ PHASE D: Regime tightening reduction ═══
    alloc_d = score_weighted(conc=1.5, vol_blend=0.2, max_position_pct=0.10, min_pos=14, invest=0.95)
    for td in [0.20, 0.30]:
        for tb in [0.10, 0.15]:
            for smb in [0.50, 0.65, 0.80]:
                _add(f"D_td{int(td*100):02d}_tb{int(tb*100):02d}_smb{int(smb*100):02d}",
                     dict(
                    mode="composite_v3", sig_weights=SIG_V3_BASE,
                    mom_thr=0.05, abs_pos=False,
                    alloc_cfg=alloc_d,
                    stop=-0.05, hurdle=0.03, trail=-0.04,
                    tighten_deg=td, tighten_bad=tb,
                    size_mult_bad=smb,
                    rebalance_freq="weekly", pb=14,
                ))

    # ═══ PHASE E: Penalty box reduction ═══
    alloc_e = score_weighted(conc=1.5, vol_blend=0.2, max_position_pct=0.10, min_pos=14, invest=0.95)
    for pb in [5, 7, 10]:
        _add(f"E_pb{pb:02d}",
             dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=alloc_e,
            stop=-0.05, hurdle=0.03, trail=-0.04,
            tighten_deg=0.30, tighten_bad=0.15,
            size_mult_bad=0.65,
            rebalance_freq="weekly", pb=pb,
        ))

    # ═══ PHASE F: Combined best ideas ═══
    for conc in [1.0, 1.25]:
        for pb in [7, 10]:
            _add(f"F_c{int(conc*100):03d}_pb{pb:02d}_wide",
                 dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=score_weighted(conc=conc, vol_blend=0.2, max_position_pct=0.10,
                                        min_pos=14, invest=0.95),
                stop=-0.06, hurdle=0.04, trail=-0.04,
                tighten_deg=0.25, tighten_bad=0.12,
                size_mult_bad=0.65,
                rebalance_freq="weekly", pb=pb,
            ))

    for conc in [1.0, 1.25]:
        _add(f"F_c{int(conc*100):03d}_g29sig",
             dict(
            mode="composite_ewlsr", sig_weights=SIG_G29,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(conc=conc, vol_blend=0.2, max_position_pct=0.10,
                                    min_pos=14, invest=0.95),
            stop=-0.06, hurdle=0.04, trail=-0.04,
            tighten_deg=0.25, tighten_bad=0.12,
            size_mult_bad=0.65,
            rebalance_freq="weekly", pb=7,
        ))

    _add("F_c100_invest100",
         dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=1.0, vol_blend=0.2, max_position_pct=0.10,
                                min_pos=14, invest=1.0),
        stop=-0.06, hurdle=0.04, trail=-0.04,
        tighten_deg=0.25, tighten_bad=0.12,
        size_mult_bad=0.65,
        rebalance_freq="weekly", pb=7,
    ))

    for vb in [0.3, 0.4]:
        _add(f"F_c125_vb{int(vb*100):02d}",
             dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(conc=1.25, vol_blend=vb, max_position_pct=0.10,
                                    min_pos=14, invest=0.95),
            stop=-0.06, hurdle=0.04, trail=-0.04,
            tighten_deg=0.25, tighten_bad=0.12,
            size_mult_bad=0.65,
            rebalance_freq="weekly", pb=7,
        ))

    return configs


# ── Engine builder ─────────────────────────────────────────────────────

def make_engine(price_store, indicator_data, universe, cfg):
    from engine import BacktestEngine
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
        rm_policy=make_rm(
            stop=cfg["stop"], hurdle=cfg["hurdle"], trail=cfg["trail"],
            tighten_deg=cfg["tighten_deg"], tighten_bad=cfg["tighten_bad"],
            size_mult_bad=cfg["size_mult_bad"],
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


# ── Main ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    harness = SweepHarness(
        name="Gen 34A: Allocator Flattening + RM Softening",
        build_configs=build_configs,
        make_engine=make_engine,
        csv_prefix="gen34a_alloc_rm",
        phase_summaries=[
            ("B: Allocator flattening", "B_", "avg_pos_good"),
            ("C: RM softening", "C_", "avg_hold"),
            ("D: Regime tightening reduction", "D_", "avg_exp"),
            ("E: Penalty box reduction", "E_", "ann_pct"),
            ("F: Combined", "F_", "ann_pct"),
        ],
    )
    harness.run()
