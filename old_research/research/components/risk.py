"""
research.components.risk — Shared RM builders for research sweeps.

Provides factory functions that wire up the standard RM stack
(AdaptivePositionRM + D2ReversalRM + RegimeFilterRM) with various
parameter combinations. Run scripts call these instead of duplicating
the wiring.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from rm_policy import (
    AdaptivePositionRM, 
    AdaptiveSoftTrailPositionRM, 
    CompositeRM, 
    D2ReversalRM, 
    RegimeFilterRM,
)


def make_rm(
    # ── AdaptivePositionRM params (Gen32 defaults) ──
    stop: float = -0.04,
    hurdle: float = 0.03,
    trail: float = -0.03,
    tighten_deg: float = 0.40,
    tighten_bad: float = 0.20,
    trail_trim_pct: float = 1.0,              # 1.0 = full exit, <1.0 = partial trim
    trail_cooldown_days: int = -1,            # -1=engine PB, 0=soft trail, >0=explicit
    stop_reentry_mult: float = 0.5,           # re-entry size mult after stop (0.5=half)
    trail_reentry_mult: float = 0.8,          # re-entry size mult after trail (0.8=80%)
    # ── RegimeFilterRM params ──
    size_mult_bad: float = 0.50,
    size_mult_degraded: float = 0.50,
    spy_ma_window: int = 200,
    spy_ma_degraded_window: int = 50,
    vol_threshold: float = 0.30,
    vol_window: int = 20,
    regime_dd_exit_threshold: float = -0.25,
    regime_force_exit: bool = False,
    # ── D2ReversalRM params ──
    er_threshold: float = 0.4,
    # ── Shared ──
    min_hold_days: int = 3,
) -> CompositeRM:
    """
    Build the standard 3-layer RM stack.

    Returns CompositeRM([AdaptivePositionRM, D2ReversalRM, RegimeFilterRM]).
    All parameters have Gen32 defaults — every value visible at call site.
    """
    regime = RegimeFilterRM(
        spy_ma_window=spy_ma_window,
        spy_ma_degraded_window=spy_ma_degraded_window,
        vol_threshold=vol_threshold,
        vol_window=vol_window,
        dd_exit_threshold=regime_dd_exit_threshold,
        force_exit=regime_force_exit,
        size_mult_degraded=size_mult_degraded,
        size_mult_bad=size_mult_bad,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=stop,
        hwm_hurdle=hurdle,
        trail_stop=trail,
        min_hold_days=min_hold_days,
        regime_source=regime,
        regime_tighten_degraded=tighten_deg,
        regime_tighten_bad=tighten_bad,
        trail_trim_pct=trail_trim_pct,
        trail_cooldown_days=trail_cooldown_days,
        stop_reentry_mult=stop_reentry_mult,
        trail_reentry_mult=trail_reentry_mult,
    )
    d2 = D2ReversalRM(
        er_threshold=er_threshold,
        min_hold_days=min_hold_days,
    )
    return CompositeRM([adaptive, d2, regime])

def make_softrail_rm(
    stop: float = -0.04,
    hurdle: float = 0.03,
    trail: float = -0.03,
    tighten_deg: float = 0.40,
    tighten_bad: float = 0.20,
    size_mult_bad: float = 0.50,
    trail_trim_pct: float = 0.5,
    er_threshold: float = 0.4,
    min_hold_days: int = 3,
    spy_ma_window: int = 200,
) -> CompositeRM:
    """
    Build the SoftTrail 3-layer RM stack with partial trail exits.

    Key difference from make_rm():
    - trail_cooldown_days=0 → trail exits skip penalty box (soft trail)
    - Default trail_trim_pct=0.5 (sell 50% on first trail, 100% on second)

    Returns CompositeRM([AdaptivePositionRM, D2ReversalRM, RegimeFilterRM]).
    """
    return make_rm(
        stop=stop, hurdle=hurdle, trail=trail,
        tighten_deg=tighten_deg, tighten_bad=tighten_bad,
        size_mult_bad=size_mult_bad, trail_trim_pct=trail_trim_pct,
        trail_cooldown_days=0,  # soft trail: no cooldown on trail exits
        er_threshold=er_threshold, min_hold_days=min_hold_days,
        spy_ma_window=spy_ma_window,
    )
