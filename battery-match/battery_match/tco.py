"""Total cost of ownership for a battery pack over an ownership horizon."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .cells import PackSpec
from .driver import DutyCycle


@dataclass
class TcoResult:
    pack_cost_usd: float
    life_years: float
    replacements: int
    replacement_cost_usd: float
    energy_cost_usd: float
    total_usd: float
    cost_per_km: float


def compute_tco(pack: PackSpec, duty: DutyCycle, years: int, km_per_year: float,
                electricity_usd_per_kwh: float, cycle_life_years: float,
                calendar_life_years: float, salvage_fraction: float = 0.1) -> TcoResult:
    energy_kwh = pack.energy_wh / 1000.0
    pack_cost = energy_kwh * pack.cell.cost_per_kwh + 45.0  # cells + BMS board

    life_years = min(calendar_life_years, max(cycle_life_years, 0.5))
    replacements = max(0, math.ceil(years / life_years) - 1)
    replacement_cost = replacements * pack_cost

    energy_cost = (km_per_year * years * duty.wh_per_km / 1000.0
                   * electricity_usd_per_kwh)
    total = pack_cost + replacement_cost + energy_cost
    total -= pack_cost * salvage_fraction  # residual pack value at horizon

    km_total = km_per_year * years
    return TcoResult(
        pack_cost_usd=pack_cost,
        life_years=life_years,
        replacements=replacements,
        replacement_cost_usd=replacement_cost,
        energy_cost_usd=energy_cost,
        total_usd=max(total, pack_cost),
        cost_per_km=total / km_total if km_total else 0.0,
    )