"""
research.components.allocators — Shared allocator config helpers for research.

Provides shorthand factory functions for building allocator config dicts.
"""
from __future__ import annotations


def score_weighted(
    conc: float = 2.0,
    vol_blend: float = 0.2,
    max_position_pct: float = 0.15,
    min_pos: int = 10,
    max_pos: int = 20,
    invest: float = 0.95,
    min_position_pct: float = 0.02,
) -> dict:
    """Build a ScoreWeighted allocator config dict with Gen32 defaults."""
    return {
        "type": "score_weighted",
        "max_positions": max_pos,
        "min_positions": min_pos,
        "concentration": conc,
        "vol_blend": vol_blend,
        "max_position_pct": max_position_pct,
        "min_position_pct": min_position_pct,
        "invest_pct": invest,
    }


def vol_parity(
    max_pos: int = 20,
    target_vol_pct: float = 0.020,
    normalise: bool = False,
    max_position_pct: float = 0.25,
    min_position_pct: float = 0.01,
) -> dict:
    """Build a VolParity allocator config dict."""
    return {
        "type": "vol_parity",
        "max_positions": max_pos,
        "target_vol_pct": target_vol_pct,
        "normalise": normalise,
        "max_position_pct": max_position_pct,
        "min_position_pct": min_position_pct,
    }
