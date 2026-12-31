"""Matching engine: score battery packs against driver duty cycles.

A multi-criteria decision engine: for every cell in the catalog it builds a
reference pack (~384 V, sized to the driver's energy need), scores it on
range, cost, longevity, performance, weight, climate tolerance and charging
speed, and returns a ranked list of recommendations with plain-text reasons.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional

from .cells import CellSpec, PackSpec, CellCatalog
from .driver import (CLIMATE_TEMP_MAX, CLIMATE_TEMP_MIN, DriverProfile,
                     DutyCycle, estimate_duty_cycle)
from .tco import compute_tco

PRIORITY_WEIGHTS = {
    "balanced": dict(range=0.25, cost=0.22, longevity=0.18, performance=0.12,
                     weight=0.08, climate=0.07, charging=0.08),
    "range": dict(range=0.50, cost=0.12, longevity=0.10, performance=0.10,
                  weight=0.04, climate=0.06, charging=0.08),
    "cost": dict(range=0.18, cost=0.50, longevity=0.12, performance=0.08,
                 weight=0.04, climate=0.04, charging=0.04),
    "longevity": dict(range=0.12, cost=0.18, longevity=0.50, performance=0.08,
                      weight=0.04, climate=0.04, charging=0.04),
    "performance": dict(range=0.22, cost=0.13, longevity=0.12, performance=0.40,
                        weight=0.04, climate=0.03, charging=0.06),
}
assert all(abs(sum(w.values()) - 1.0) < 1e-9 for w in PRIORITY_WEIGHTS.values())

REF_PACK_VOLTAGE_V = 384.0
BMS_BOARD_COST_USD = 45.0
ELECTRICITY_USD_PER_KWH = 0.15
DEFAULT_KM_PER_YEAR = 15000.0
DEFAULT_OWNERSHIP_YEARS = 8


@dataclass
class ScoreBreakdown:
    total: float
    range_score: float
    cost_score: float
    longevity_score: float
    performance_score: float
    weight_score: float
    climate_score: float
    charging_score: float
    reasons: List[str] = field(default_factory=list)


@dataclass
class Recommendation:
    rank: int
    pack: PackSpec
    breakdown: ScoreBreakdown
    est_range_km: float
    est_pack_cost_usd: float
    est_tco_usd: float
    cost_per_km_usd: float


class BatteryMatcher:
    def __init__(self, catalog: Optional[CellCatalog] = None,
                 electricity_usd_per_kwh: float = ELECTRICITY_USD_PER_KWH,
                 km_per_year: float = DEFAULT_KM_PER_YEAR,
                 ownership_years: int = DEFAULT_OWNERSHIP_YEARS) -> None:
        self.catalog = catalog or CellCatalog()
        self.electricity_usd_per_kwh = electricity_usd_per_kwh
        self.km_per_year = km_per_year
        self.ownership_years = ownership_years

    def _build_reference_pack(self, cell: CellSpec,
                              required_energy_wh: float) -> PackSpec:
        series = max(1, round(REF_PACK_VOLTAGE_V / cell.nominal_voltage_v))
        parallel = max(1, math.ceil(required_energy_wh / (series * cell.energy_wh)))
        return self.catalog.build_pack(cell, series, parallel)

    def match(self, driver: DriverProfile, top_n: int = 5,
              priority: str = "balanced") -> List[Recommendation]:
        duty = estimate_duty_cycle(driver)
        years = driver.years_ownership or self.ownership_years
        weights = PRIORITY_WEIGHTS[priority]

        candidates = []
        for cell in self.catalog.all():
            pack = self._build_reference_pack(cell, duty.required_pack_energy_wh)
            est_range = pack.estimated_range_km(duty.wh_per_km)

            # ---- hard feasibility filters ----
            pack_peak_power_w = pack.max_discharge_current_a * pack.nominal_voltage_v
            if pack_peak_power_w < duty.peak_power_w * 1.05:
                continue
            if driver.min_range_km and est_range < driver.min_range_km * 0.95:
                continue
            single_day_km = driver.daily_km
            if est_range < single_day_km * 0.6:
                continue  # cannot cover even one driving day

            usable_energy = pack.usable_energy_wh(dod=0.90)
            range_score = min(1.0, usable_energy / duty.required_pack_energy_wh)
            if driver.min_range_km:
                margin = est_range / max(driver.min_range_km, 1.0)
                range_score = min(1.0, range_score * (0.8 + 0.2 * margin))

            performance_score = min(1.0, pack_peak_power_w / duty.peak_power_w)

            charge_power_w = pack.max_charge_current_a * pack.nominal_voltage_v
            hours_to_charge = (duty.daily_energy_wh / charge_power_w
                               if charge_power_w else float("inf"))
            charging_score = (1.0 if driver.charging_access in ("home", "work")
                              else min(1.0, 2.0 / max(hours_to_charge, 0.05)))

            tmin_ok = cell.temp_min_c <= CLIMATE_TEMP_MIN[driver.climate]
            tmax_ok = cell.temp_max_c >= CLIMATE_TEMP_MAX[driver.climate]
            climate_score = (1.0 if (tmin_ok and tmax_ok)
                             else (0.7 if (tmin_ok or tmax_ok) else 0.3))

            cycles_per_year = max(duty.cycles_per_year, 1.0)
            cycle_life_years = cell.cycle_life_at_80_dod / cycles_per_year
            life_years = min(cycle_life_years, cell.calendar_life_years)
            longevity_score = min(1.0, life_years / years)

            candidates.append({
                "cell": cell, "pack": pack, "duty": duty,
                "range_score": range_score,
                "performance_score": performance_score,
                "charging_score": charging_score,
                "climate_score": climate_score,
                "longevity_score": longevity_score,
                "mass_kg": pack.mass_kg,
                "cycle_life_years": life_years,
                "est_range_km": est_range,
            })

        if not candidates:
            return []

        # ---- normalize cost & weight across candidates ----
        costs = [(c["pack"].energy_wh / 1000.0) * c["cell"].cost_per_kwh
                 + BMS_BOARD_COST_USD for c in candidates]
        masses = [c["mass_kg"] for c in candidates]
        c_min, c_max = min(costs), max(costs)
        m_min, m_max = min(masses), max(masses)
        c_span = c_max - c_min
        m_span = m_max - m_min

        for c, cost, mass in zip(candidates, costs, masses):
            c["cost_score"] = 1.0 if c_span == 0 else 1.0 - (cost - c_min) / c_span
            c["weight_score"] = (1.0 if m_span == 0
                                 else 1.0 - (mass - m_min) / m_span)

            tco = compute_tco(c["pack"], c["duty"], years, self.km_per_year,
                              self.electricity_usd_per_kwh,
                              cycle_life_years=c["cycle_life_years"],
                              calendar_life_years=c["cell"].calendar_life_years)
            c["est_pack_cost_usd"] = cost
            c["est_tco_usd"] = tco.total_usd
            c["cost_per_km_usd"] = tco.cost_per_km

        # ---- weighted total + reasons ----
        scored = []
        for c in candidates:
            b = ScoreBreakdown(
                total=0.0,
                range_score=c["range_score"],
                cost_score=c["cost_score"],
                longevity_score=c["longevity_score"],
                performance_score=c["performance_score"],
                weight_score=c["weight_score"],
                climate_score=c["climate_score"],
                charging_score=c["charging_score"],
            )
            b.total = (weights["range"] * b.range_score
                       + weights["cost"] * b.cost_score
                       + weights["longevity"] * b.longevity_score
                       + weights["performance"] * b.performance_score
                       + weights["weight"] * b.weight_score
                       + weights["climate"] * b.climate_score
                       + weights["charging"] * b.charging_score)
            b.reasons = self._reasons(c, b, driver, duty)
            c["reasons"] = b.reasons
            scored.append((b.total, c))

        scored.sort(key=lambda item: item[0], reverse=True)

        out: List[Recommendation] = []
        for rank, (total, c) in enumerate(scored[:top_n], start=1):
            out.append(Recommendation(
                rank=rank,
                pack=c["pack"],
                breakdown=ScoreBreakdown(
                    total=total,
                    range_score=c["range_score"],
                    cost_score=c["cost_score"],
                    longevity_score=c["longevity_score"],
                    performance_score=c["performance_score"],
                    weight_score=c["weight_score"],
                    climate_score=c["climate_score"],
                    charging_score=c["charging_score"],
                    reasons=c.get("reasons", []),
                ),
                est_range_km=c["est_range_km"],
                est_pack_cost_usd=c["est_pack_cost_usd"],
                est_tco_usd=c["est_tco_usd"],
                cost_per_km_usd=c["cost_per_km_usd"],
            ))
        return out

    @staticmethod
    def _reasons(c: dict, b: ScoreBreakdown, driver: DriverProfile,
                 duty: DutyCycle) -> List[str]:
        pack: PackSpec = c["pack"]
        cell: CellSpec = c["cell"]
        reasons: List[str] = []

        range_multiple = pack.estimated_range_km(duty.wh_per_km) / max(driver.daily_km, 1.0)
        if b.range_score >= 0.95:
            reasons.append(
                f"Usable energy gives ≈{pack.estimated_range_km(duty.wh_per_km):.0f} km "
                f"({range_multiple:.1f}× your daily need)"
            )
        else:
            reasons.append(f"Estimated range ≈{pack.estimated_range_km(duty.wh_per_km):.0f} km/day")

        if b.longevity_score >= 0.9:
            reasons.append(
                f"{cell.chemistry} cycle life ({cell.cycle_life_at_80_dod:,} @80% DoD) "
                f"comfortably covers the {driver.years_ownership or 8}-yr horizon"
            )
        if b.cost_score >= 0.8:
            reasons.append("Lowest-cost tier among feasible packs")

        chem = cell.chemistry
        if chem == "LFP":
            reasons.append("LFP: safe, cobalt-free, tolerant of high-SoC daily use")
        elif chem == "NMC":
            reasons.append("NMC: high energy density — best range per kilogram")
        elif chem == "NCA":
            reasons.append("NCA: highest specific energy — max range, minimal weight")
        elif chem == "LTO":
            reasons.append("LTO: ultra-fast charging and extreme cycle life")
        elif chem == "NAION":
            reasons.append("Na-ion: cheap, cobalt-free, strong cold-temperature performance")
        elif chem == "LISULFUR":
            reasons.append("Li-S: very high specific energy — watch cycle life")

        if not (cell.temp_min_c <= -10.0 and cell.temp_max_c >= 45.0):
            reasons.append("Verify thermal limits for extreme climates")
        return reasons