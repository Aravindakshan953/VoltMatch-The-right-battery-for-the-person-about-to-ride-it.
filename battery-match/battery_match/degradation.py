"""Ageing models: cycle wear, calendar wear, SoH projection.

Simple, physics-inspired models that run in milliseconds and need only
datasheet numbers (cycle life at 80% DoD, calendar life).
"""

from __future__ import annotations

from typing import List, Tuple


def cycle_life_at_dod(dod: float, n80: int, k: float = 1.5) -> float:
    """Cycle life at depth-of-discharge, normalized to n80 at 80% DoD."""
    dod = min(max(dod, 0.02), 1.0)
    return n80 * (0.8 / dod) ** k


def cycle_wear(dod: float, n80: int, k: float = 1.5) -> float:
    """Fraction of life consumed by one cycle at DoD."""
    return 1.0 / cycle_life_at_dod(dod, n80, k)


def calendar_wear(years: float, calendar_life_years: float, avg_temp_c: float,
                  ref_temp_c: float = 25.0, rule_of_thumb_c: float = 10.0) -> float:
    """Calendar life consumed (rate doubles per 10 °C above reference)."""
    accel = 2.0 ** ((avg_temp_c - ref_temp_c) / rule_of_thumb_c)
    return min(years / calendar_life_years * accel, 1.0)


def project_soh(cycles_at_dod: List[Tuple[float, float]], n80: int,
                years: float, calendar_life_years: float, avg_temp_c: float,
                k: float = 1.5) -> Tuple[float, float, float]:
    """SoH = 1 - cycle wear - calendar wear.

    Returns (soh, cycle_wear, calendar_wear), each in [0, 1].
    """
    cycle_wear_total = sum(cycle_wear(d, n80, k) * n for d, n in cycles_at_dod)
    cal_wear = calendar_wear(years, calendar_life_years, avg_temp_c)
    soh = 1.0 - cycle_wear_total - cal_wear
    return max(soh, 0.0), min(cycle_wear_total, 1.0), min(cal_wear, 1.0)


def resistance_factor(soh: float) -> float:
    """Series-resistance growth multiplier as SoH fades (empirical)."""
    return 1.0 + 2.0 * (1.0 - soh)