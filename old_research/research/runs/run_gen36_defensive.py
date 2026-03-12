"""
run_gen36_defensive.py — Gen 36: Defensive / Degraded-Regime Portfolio Sweep
=============================================================================
Objective: find optimal configurations for capital preservation during
degraded and bad market regimes. These portfolios become COP constituents
that receive higher weight when regime tilts defensive.

Key levers (ranked by expected impact):
  1. Allocator type: VolParity(normalise=True) vs ScoreWeighted(low conc)
  2. Regime tightening: aggressive td/tb (0.50-0.70) vs gen32 baseline (0.40/0.20)
  3. size_mult_bad: 0.0 (full block) vs 0.25-0.50 (reduced)
  4. Momentum gate: 0.10-0.20 (higher = fewer but stronger entries)
  5. Stop/trail: tighter (-3%/-2.5%) vs baseline (-4%/-3%)
  6. invest_pct: 0.80-0.90 (cash buffer)

Evaluation targets (defensive-specific — MDD is primary):
  - MDD > -7%  (primary)
  - Ann > 12%  (secondary — some return sacrifice acceptable)
  - Sharpe > 1.3
  - Calmar > 2.0
  - Avg positions > 8

Phases:
  A: Reference — gen32 champion + gen23 champion baselines
  B: Conservative VolParity — high gate, tight RM, full regime block
  C: Adaptive ScoreWeighted — moderate gate, heavy tightening, partial block
  D: Signal mode comparison — composite_v3 vs composite_ewlsr
  E: Combined best ideas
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


# ── Defensive-specific targets ────────────────────────────────────────

DEFENSIVE_TARGETS = SweepTargets(
    ann_pct=12.0,        # lower bar than gen32 (24%) — defensive focus
    mdd_pct=-7.0,        # primary: tight MDD
    avg_pos_good=8.0,    # reasonable diversification
    avg_hold=10.0,       # shorter holds OK for defensive
    avg_exp=50.0,        # lower exposure OK (cash buffer)
)


# ── Config builder ─────────────────────────────────────────────────────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ═══ PHASE A: REFERENCE — baselines ═══
    _add("REF_gen32", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=2.0, vol_blend=0.2, max_position_pct=0.15,
                                 min_pos=10, invest=0.95),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
    ))

    _add("REF_gen23_vp", dict(
        mode="composite_ewlsr", sig_weights=SIG_G29,
        mom_thr=0.15, abs_pos=False,
        alloc_cfg={"type": "vol_parity", "max_positions": 20,
                   "target_vol_pct": 0.015, "normalise": True,
                   "max_position_pct": 0.10, "min_position_pct": 0.02},
        stop=-0.04, hurdle=0.05, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.0,
        rebalance_freq="weekly", pb=21,
    ))

    # ═══ PHASE B: Conservative VolParity ═══
    # High gate (0.10-0.20), tight RM, full regime block, VolParity
    for gate in [0.10, 0.15, 0.20]:
        for stop, trail in [(-0.035, -0.025), (-0.04, -0.03), (-0.03, -0.02)]:
            for td, tb in [(0.50, 0.30), (0.60, 0.40), (0.70, 0.50)]:
                for invest in [0.85, 0.90]:
                    label = (f"B_g{int(gate*100):02d}_s{int(abs(stop)*1000):03d}"
                             f"_t{int(abs(trail)*1000):03d}_td{int(td*100):02d}"
                             f"_i{int(invest*100):02d}")
                    _add(label, dict(
                        mode="composite_v3", sig_weights=SIG_V3_BASE,
                        mom_thr=gate, abs_pos=False,
                        alloc_cfg={"type": "vol_parity", "max_positions": 20,
                                   "target_vol_pct": 0.015, "normalise": True,
                                   "max_position_pct": 0.10,
                                   "min_position_pct": 0.02},
                        stop=stop, hurdle=0.03, trail=trail,
                        tighten_deg=td, tighten_bad=tb,
                        size_mult_bad=0.0,
                        rebalance_freq="weekly", pb=21,
                        invest_pct=invest,
                    ))

    # ═══ PHASE C: Adaptive ScoreWeighted ═══
    # Lower gate (0.05-0.10), heavy tightening, partial regime block
    for gate in [0.05, 0.10]:
        for conc in [1.0, 1.5]:
            for td, tb in [(0.50, 0.30), (0.60, 0.40)]:
                for smb in [0.0, 0.25, 0.30]:
                    for invest in [0.85, 0.90]:
                        label = (f"C_g{int(gate*100):02d}_c{int(conc*10):02d}"
                                 f"_td{int(td*100):02d}_smb{int(smb*100):02d}"
                                 f"_i{int(invest*100):02d}")
                        _add(label, dict(
                            mode="composite_v3", sig_weights=SIG_V3_BASE,
                            mom_thr=gate, abs_pos=False,
                            alloc_cfg=score_weighted(
                                conc=conc, vol_blend=0.2, max_position_pct=0.12,
                                min_pos=10, invest=invest),
                            stop=-0.04, hurdle=0.03, trail=-0.03,
                            tighten_deg=td, tighten_bad=tb,
                            size_mult_bad=smb,
                            rebalance_freq="weekly", pb=14,
                        ))

    # ═══ PHASE D: Signal mode comparison ═══
    # Best Phase B config with composite_ewlsr instead of composite_v3
    for gate in [0.10, 0.15]:
        for mode, sig_weights in [("composite_ewlsr", SIG_G29), ("composite_v3", SIG_V3_BASE)]:
            mode_tag = "v3" if "v3" in mode else "ew"
            _add(f"D_{mode_tag}_g{int(gate*100):02d}_tight", dict(
                mode=mode, sig_weights=sig_weights,
                mom_thr=gate, abs_pos=False,
                alloc_cfg={"type": "vol_parity", "max_positions": 20,
                           "target_vol_pct": 0.015, "normalise": True,
                           "max_position_pct": 0.10, "min_position_pct": 0.02},
                stop=-0.035, hurdle=0.03, trail=-0.025,
                tighten_deg=0.60, tighten_bad=0.40,
                size_mult_bad=0.0,
                rebalance_freq="weekly", pb=21,
            ))

    # ═══ PHASE E: Combined best ideas ═══
    # Mix best VolParity defensive + best ScoreWeighted adaptive
    for conc in [1.0, 1.25]:
        for gate in [0.10, 0.15]:
            for smb in [0.0, 0.20]:
                _add(f"E_c{int(conc*100):03d}_g{int(gate*100):02d}_smb{int(smb*100):02d}", dict(
                    mode="composite_v3", sig_weights=SIG_V3_BASE,
                    mom_thr=gate, abs_pos=False,
                    alloc_cfg=score_weighted(
                        conc=conc, vol_blend=0.3, max_position_pct=0.10,
                        min_pos=12, invest=0.85),
                    stop=-0.035, hurdle=0.03, trail=-0.025,
                    tighten_deg=0.60, tighten_bad=0.40,
                    size_mult_bad=smb,
                    rebalance_freq="weekly", pb=21,
                    stop_reentry_mult=0.4, trail_reentry_mult=0.6,
                ))

    # E: VolParity ultra-conservative
    for gate in [0.15, 0.20]:
        _add(f"E_vp_ultra_g{int(gate*100):02d}", dict(
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=gate, abs_pos=False,
            alloc_cfg={"type": "vol_parity", "max_positions": 20,
                       "target_vol_pct": 0.012, "normalise": True,
                       "max_position_pct": 0.08, "min_position_pct": 0.02},
            stop=-0.03, hurdle=0.03, trail=-0.02,
            tighten_deg=0.70, tighten_bad=0.50,
            size_mult_bad=0.0,
            rebalance_freq="weekly", pb=21,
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
    rm_kwargs = dict(
        stop=cfg["stop"], hurdle=cfg["hurdle"], trail=cfg["trail"],
        tighten_deg=cfg["tighten_deg"], tighten_bad=cfg["tighten_bad"],
        size_mult_bad=cfg["size_mult_bad"],
    )
    if "stop_reentry_mult" in cfg:
        rm_kwargs["stop_reentry_mult"] = cfg["stop_reentry_mult"]
    if "trail_reentry_mult" in cfg:
        rm_kwargs["trail_reentry_mult"] = cfg["trail_reentry_mult"]

    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=make_rm(**rm_kwargs),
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
        name="Gen 36: Defensive / Degraded-Regime Portfolio Sweep",
        build_configs=build_configs,
        make_engine=make_engine,
        csv_prefix="gen36_defensive",
        targets=DEFENSIVE_TARGETS,
        phase_summaries=[
            ("A: Reference baselines", "REF_", "calmar"),
            ("B: Conservative VolParity", "B_", "calmar"),
            ("C: Adaptive ScoreWeighted", "C_", "calmar"),
            ("D: Signal mode comparison", "D_", "calmar"),
            ("E: Combined best ideas", "E_", "calmar"),
        ],
    )
    harness.run()
