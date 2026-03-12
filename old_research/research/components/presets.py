"""
research.components.presets — Signal weight presets and default constants.

Centralised source of truth for signal weight dicts, backtest date ranges,
and other constants shared across all run scripts.
"""
from __future__ import annotations


# ── Backtest date ranges ──────────────────────────────────────────────

START      = "2006-01-01"
END        = "2024-12-31"
OOS_START  = "2016-01-01"

INITIAL_NAV = 1_000_000

PERIODS = [
    ("Full", START, END),
    ("OOS",  OOS_START, END),
]


# ── Signal weight presets ─────────────────────────────────────────────

# Gen32 champion: composite_v3 balanced
SIG_V3_BASE = dict(
    momentum_weight=0.45, pacman_weight=0.15,
    mario_weight=0.10, ewlsr_weight=0.10,
    trend_persist_weight=0.10, vol_d2_weight=0.10,
)

# Gen29 champion: composite_ewlsr (4 signals only)
SIG_G29 = dict(
    momentum_weight=0.6, pacman_weight=0.2,
    mario_weight=0.1, ewlsr_weight=0.1,
    trend_persist_weight=0.0, vol_d2_weight=0.0,
)

# Variants explored in gen33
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


# ── Gen32 champion baseline config (for reference / sensitivity) ──────

GEN32_CHAMPION = dict(
    mode="composite_v3", sig_weights=SIG_V3_BASE,
    mom_thr=0.05, abs_pos=False,
    alloc_cfg=dict(
        type="score_weighted", max_positions=20, min_positions=10,
        concentration=2.0, vol_blend=0.2, max_position_pct=0.15,
        min_position_pct=0.02, invest_pct=0.95,
    ),
    stop=-0.04, hurdle=0.03, trail=-0.03,
    tighten_deg=0.40, tighten_bad=0.20,
    size_mult_bad=0.50,
    rebalance_freq="weekly", pb=14,
)
