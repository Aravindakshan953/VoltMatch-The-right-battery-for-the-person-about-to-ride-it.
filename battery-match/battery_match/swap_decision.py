"""Swap decision engine: which pack to issue, and what to do when none fits.

Every swap is a decision. The engine scores the packs actually present at a
station (using their measured SoH, cycle count and resistance), picks the
best one for the driver's trip, and — when nothing is suitable — emits a
concrete fallback action: charge-first, route to another station, or an
explicit no-battery result with a reason the driver can understand.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from .cells import CellCatalog
from .driver import DriverProfile, DutyCycle, estimate_duty_cycle
from .inventory import BatteryPackInstance, StationInventory
from .matcher import BatteryMatcher, PRIORITY_WEIGHTS


class SwapDecision(str, Enum):
    ISSUE = "issue"                          # pack covers trip with margin
    ISSUE_WITH_WARNING = "issue_with_warning"  # pack barely covers trip
    DEFER_AND_CHARGE = "defer_and_charge"    # best pack needs charging first
    ROUTE_TO_OTHER_STATION = "route_to_other_station"  # try nearby station
    NO_BATTERY = "no_battery"                # nothing in network fits


@dataclass
class SwapResult:
    decision: SwapDecision
    selected_pack: Optional[BatteryPackInstance]
    reason: str
    projected_range_km: float
    trip_need_km: float
    margin_km: float
    score: float = 0.0
    subscores: Dict[str, float] = field(default_factory=dict)
    charge_time_min: Optional[float] = None
    alternate_stations: List[str] = field(default_factory=list)
    all_candidates: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "decision": self.decision.value,
            "selected_pack_serial": self.selected_pack.serial if self.selected_pack else None,
            "selected_pack_chemistry": self.selected_pack.cell.chemistry if self.selected_pack else None,
            "selected_pack_station": self.selected_pack.station_id if self.selected_pack else None,
            "reason": self.reason,
            "projected_range_km": round(self.projected_range_km, 1),
            "trip_need_km": round(self.trip_need_km, 1),
            "margin_km": round(self.margin_km, 1),
            "score": round(self.score, 3),
            "subscores": {k: round(v, 3) for k, v in self.subscores.items()},
            "charge_time_min": round(self.charge_time_min, 1) if self.charge_time_min is not None else None,
            "alternate_stations": self.alternate_stations,
        }


def _score_instance(
    pack: BatteryPackInstance,
    duty: DutyCycle,
    driver: DriverProfile,
    weights: Dict[str, float],
) -> Dict[str, float]:
    """Score one pack instance against a driver's duty cycle.

    Returns per-criterion scores in [0, 1] plus a weighted ``total``.
    """
    cell = pack.cell

    trip_km = driver.daily_km * duty.days_between_charge

    # --- Range: projected km vs trip need (uses real SoH & SoC) ---------
    proj_range = pack.projected_range_km(duty.wh_per_km, dod=0.90)
    range_score = min(1.0, proj_range / max(trip_km, 1.0))

    # --- Longevity: measured SoH and remaining cycle life ---------------
    life_years = (
        pack.remaining_cycle_life_fraction()
        * (cell.cycle_life_at_80_dod / max(duty.cycles_per_year, 1.0))
    )
    life_years = min(life_years, cell.calendar_life_years * pack.soh)
    longevity_score = min(1.0, life_years / max(driver.years_ownership or 8, 1))

    # --- Performance: effective resistance vs nominal (lower R = better)
    r_ratio = pack.effective_r0_mohm / max(cell.r0_mohm, 0.01)
    performance_score = min(1.0, 1.0 / max(r_ratio, 0.1)) * pack.soc

    # --- Cost: cheaper cells score higher -------------------------------
    cost_score = 1.0 / (1.0 + cell.cost_per_kwh / 200.0)

    # --- Weight: lighter packs score higher -----------------------------
    weight_score = 1.0 / (1.0 + cell.mass_kg / 2.0)

    # --- Climate: cell temp limits vs driver climate --------------------
    tmin_ok = cell.temp_min_c <= -10.0
    tmax_ok = cell.temp_max_c >= 45.0
    climate_score = 1.0 if (tmin_ok and tmax_ok) else 0.6

    # --- Charging: can it top up the daily need quickly -----------------
    charge_power_w = cell.max_charge_current_a() * cell.nominal_voltage_v
    charge_score = min(1.0, charge_power_w / max(duty.daily_energy_wh, 1.0))

    subscores = {
        "range": range_score,
        "cost": cost_score,
        "longevity": longevity_score,
        "performance": performance_score,
        "weight": weight_score,
        "climate": climate_score,
        "charging": charge_score,
    }
    subscores["total"] = sum(weights[k] * v for k, v in subscores.items())
    return subscores


def decide_swap(
    driver: DriverProfile,
    station_inventory: StationInventory,
    matcher: BatteryMatcher,
    duty: Optional[DutyCycle] = None,
    min_soh: float = 0.70,
    min_soc: float = 0.25,
    warning_margin: float = 0.10,
    alternate_stations: Optional[List[StationInventory]] = None,
    charge_power_kw: float = 7.0,
) -> SwapResult:
    """Decide which battery to issue to a driver at a swap station.

    Parameters
    ----------
    driver : DriverProfile
        The driver requesting a swap.
    station_inventory : StationInventory
        Packs physically present at this station.
    matcher : BatteryMatcher
        Scoring engine (priority weights come from here).
    duty : DutyCycle, optional
        Pre-computed duty cycle; estimated from ``driver`` if omitted.
    min_soh : float
        Minimum pack health to consider (default 70 %).
    min_soc : float
        Minimum pack charge to consider (default 25 %).
    warning_margin : float
        Extra range margin (fraction of trip) above which the decision is
        a plain ISSUE; below it, ISSUE_WITH_WARNING.
    alternate_stations : list of StationInventory, optional
        Nearby stations to check when this station has no fit.
    charge_power_kw : float
        Station charger power, used to compute charge-first time.

    Returns
    -------
    SwapResult
        Decision, reason, selected pack (if any), and fallback actions.
    """
    if duty is None:
        duty = estimate_duty_cycle(driver)

    trip_need_km = driver.daily_km * duty.days_between_charge
    weights = PRIORITY_WEIGHTS.get(driver.priority, PRIORITY_WEIGHTS["balanced"])

    # --- gather candidates from this station ---------------------------
    candidates = station_inventory.available(min_soh=min_soh, min_soc=min_soc)

    scored: List[Dict[str, Any]] = []
    for pack in candidates:
        subscores = _score_instance(pack, duty, driver, weights)
        proj_range = pack.projected_range_km(duty.wh_per_km, dod=0.90)
        scored.append({
            "pack": pack,
            "subscores": subscores,
            "score": subscores["total"],
            "projected_range_km": proj_range,
            "soh": pack.soh,
            "soc": pack.soc,
            "serial": pack.serial,
        })

    scored.sort(key=lambda x: x["score"], reverse=True)

    # --- no candidates at this station ---------------------------------
    if not scored:
        alternate_ids: List[str] = []
        if alternate_stations:
            for st in alternate_stations:
                if st.available(min_soh=min_soh, min_soc=min_soc):
                    alternate_ids.append(st.station_id)
        if alternate_ids:
            return SwapResult(
                decision=SwapDecision.ROUTE_TO_OTHER_STATION,
                selected_pack=None,
                reason=(
                    f"No pack at {station_inventory.station_id} meets "
                    f"min SoH {min_soh:.0%} / min SoC {min_soc:.0%}. "
                    f"Route driver to: {', '.join(alternate_ids)}."
                ),
                projected_range_km=0.0,
                trip_need_km=trip_need_km,
                margin_km=-trip_need_km,
                alternate_stations=alternate_ids,
            )
        return SwapResult(
            decision=SwapDecision.NO_BATTERY,
            selected_pack=None,
            reason=(
                f"No suitable battery at {station_inventory.station_id} "
                f"(min SoH {min_soh:.0%}, min SoC {min_soc:.0%}). "
                f"Driver needs {trip_need_km:.0f} km; no qualifying pack."
            ),
            projected_range_km=0.0,
            trip_need_km=trip_need_km,
            margin_km=-trip_need_km,
        )

    best = scored[0]
    proj_range = best["projected_range_km"]
    margin_km = proj_range - trip_need_km

    # charge time if pack is below the energy needed for the trip
    energy_needed_wh = trip_need_km * duty.wh_per_km / 0.90
    energy_available_wh = best["pack"].effective_capacity_wh * best["pack"].soc
    energy_deficit_wh = max(0.0, energy_needed_wh - energy_available_wh)
    charge_time_min = (
        (energy_deficit_wh / (charge_power_kw * 1000.0)) * 60.0
        if energy_deficit_wh > 0 else 0.0
    )

    # --- classify decision ---------------------------------------------
    alternate_ids: List[str] = []
    if alternate_stations:
        for st in alternate_stations:
            for cand in st.available(min_soh=min_soh, min_soc=min_soc):
                if cand.projected_range_km(duty.wh_per_km, dod=0.90) >= trip_need_km:
                    alternate_ids.append(st.station_id)
                    break

    if proj_range >= trip_need_km * (1.0 + warning_margin):
        decision = SwapDecision.ISSUE
        reason = (
            f"Issue {best['serial']} ({best['pack'].cell.chemistry}, "
            f"SoH {best['pack'].soh:.0%}, SoC {best['pack'].soc:.0%}): "
            f"projects {proj_range:.0f} km vs {trip_need_km:.0f} km needed "
            f"({margin_km:.0f} km margin). Score {best['score']:.2f}."
        )
    elif proj_range >= trip_need_km:
        decision = SwapDecision.ISSUE_WITH_WARNING
        reason = (
            f"Issue {best['serial']} ({best['pack'].cell.chemistry}, "
            f"SoH {best['pack'].soh:.0%}): projects {proj_range:.0f} km vs "
            f"{trip_need_km:.0f} km needed — margin only {margin_km:.0f} km. "
            f"Advise conservative driving."
        )
    elif 0 < charge_time_min <= 60:
        decision = SwapDecision.DEFER_AND_CHARGE
        reason = (
            f"Best pack {best['serial']} projects {proj_range:.0f} km "
            f"(< {trip_need_km:.0f} km needed). Charge ≈{charge_time_min:.0f} min "
            f"at {charge_power_kw} kW, then issue."
        )
    elif alternate_ids:
        decision = SwapDecision.ROUTE_TO_OTHER_STATION
        reason = (
            f"No pack at {station_inventory.station_id} covers {trip_need_km:.0f} km. "
            f"Best here: {best['serial']} ({proj_range:.0f} km). Route to: "
            f"{', '.join(alternate_ids)}."
        )
    else:
        decision = SwapDecision.NO_BATTERY
        reason = (
            f"No battery can cover {trip_need_km:.0f} km. Best available: "
            f"{best['serial']} ({proj_range:.0f} km). Suggest partial charge "
            f"or shorter trip."
        )

    return SwapResult(
        decision=decision,
        selected_pack=best["pack"] if decision in (
            SwapDecision.ISSUE,
            SwapDecision.ISSUE_WITH_WARNING,
            SwapDecision.DEFER_AND_CHARGE,
        ) else None,
        reason=reason,
        projected_range_km=proj_range,
        trip_need_km=trip_need_km,
        margin_km=margin_km,
        score=best["score"],
        subscores=best["subscores"],
        charge_time_min=charge_time_min if charge_time_min > 0 else None,
        alternate_stations=alternate_ids,
        all_candidates=scored,
    )