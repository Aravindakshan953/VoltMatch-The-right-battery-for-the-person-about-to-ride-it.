"""Driver profiling & duty-cycle estimation.

Converts a DriverProfile into a DutyCycle: Wh/km corrected for speed,
climate, terrain, payload and highway share, plus the pack energy required
to serve that driver with a 25% buffer at <= 85% usable DoD.
"""

from __future__ import annotations

from dataclasses import dataclass

BASE_WH_PER_KM = 160.0  # sedan-class EV @ 50 km/h, temperate, flat, 75 kg payload

CLIMATE_FACTOR = {"temperate": 1.00, "hot": 1.10, "cold": 1.25}
TERRAIN_FACTOR = {"flat": 1.00, "hilly": 1.10, "mountain": 1.20}
CLIMATE_TEMP_MIN = {"temperate": 0.0, "hot": 10.0, "cold": -10.0}
CLIMATE_TEMP_MAX = {"temperate": 40.0, "hot": 50.0, "cold": 35.0}
DAYS_BETWEEN_CHARGE = {"home": 1, "work": 1, "public_only": 2}


@dataclass
class DriverProfile:
    name: str
    daily_km: float
    avg_speed_kmh: float
    highway_fraction: float = 0.30
    climate: str = "temperate"      # temperate | hot | cold
    terrain: str = "flat"           # flat | hilly | mountain
    charging_access: str = "home"   # home | work | public_only
    budget_usd: float = 25000.0
    payload_kg: float = 75.0
    min_range_km: float = 0.0
    priority: str = "balanced"      # balanced | range | cost | longevity | performance
    years_ownership: int = 8


@dataclass
class DutyCycle:
    wh_per_km: float                # energy consumption [Wh/km]
    daily_energy_wh: float
    days_between_charge: int
    required_pack_energy_wh: float  # pack energy with buffer at 85% DoD
    avg_power_w: float
    peak_power_w: float
    cycles_per_year: float


def estimate_duty_cycle(driver: DriverProfile) -> DutyCycle:
    v = driver.avg_speed_kmh

    # Speed factor: rolling resistance + aero drag around a 50 km/h reference
    speed_factor = 1.0 + 0.006 * (v - 50.0) + 0.00012 * max(v - 50.0, 0.0) ** 2
    speed_factor = max(speed_factor, 0.65)

    f_highway = 1.0 + 0.12 * driver.highway_fraction   # sustained aero drag
    f_climate = CLIMATE_FACTOR[driver.climate]         # HVAC + cell performance
    f_terrain = TERRAIN_FACTOR[driver.terrain]         # grade / rolling resistance
    f_payload = 1.0 + 0.005 * max(driver.payload_kg - 75.0, 0.0) / 50.0

    wh_per_km = (BASE_WH_PER_KM * speed_factor * f_highway * f_climate
                 * f_terrain * f_payload)
    daily_energy_wh = wh_per_km * driver.daily_km
    days = DAYS_BETWEEN_CHARGE[driver.charging_access]

    # 25% buffer, keep usable depth-of-discharge <= 85%
    required_pack_energy_wh = daily_energy_wh * days * 1.25 / 0.85

    avg_power_w = wh_per_km * v  # Wh/km * km/h = W
    peak_power_w = avg_power_w * (2.2 + 0.8 * driver.highway_fraction)

    return DutyCycle(
        wh_per_km=wh_per_km,
        daily_energy_wh=daily_energy_wh,
        days_between_charge=days,
        required_pack_energy_wh=required_pack_energy_wh,
        avg_power_w=avg_power_w,
        peak_power_w=peak_power_w,
        cycles_per_year=365.0 / days,
    )