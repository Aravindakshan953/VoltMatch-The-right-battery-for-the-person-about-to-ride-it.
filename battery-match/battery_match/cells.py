"""Battery cell & pack catalog.

Defines the battery building blocks used by the matching engine and the
digital BMS simulator. Every cell carries enough information to (a) score it
against a driver's duty cycle and (b) simulate it inside a BMS: open-circuit-
voltage (OCV) curve for voltage->SOC estimation, series resistance R0 and a
first-order RC polarization pair (R1, C1) for the equivalent-circuit model,
and Qnom for the coulomb counter.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

__all__ = [
    "CellSpec", "PackSpec", "CellCatalog", "DEFAULT_CELLS", "DEFAULT_OCV_CURVES",
    "build_pack",
]

# --------------------------------------------------------------------------- #
# Default OCV curves (state-of-charge [0,1] -> voltage). Piecewise linear.
# These are illustrative curves; replace with measured cell data for production.
# --------------------------------------------------------------------------- #
DEFAULT_OCV_CURVES: Dict[str, List[Tuple[float, float]]] = {
    "LFP": [
        (0.00, 3.00), (0.05, 3.10), (0.10, 3.20), (0.20, 3.25),
        (0.50, 3.28), (0.80, 3.30), (0.95, 3.35), (1.00, 3.45),
    ],
    "NMC": [
        (0.00, 2.80), (0.10, 3.50), (0.30, 3.65), (0.50, 3.75),
        (0.80, 3.90), (0.95, 4.05), (1.00, 4.20),
    ],
    "NCA": [
        (0.00, 2.80), (0.10, 3.55), (0.30, 3.70), (0.50, 3.80),
        (0.80, 3.95), (0.95, 4.08), (1.00, 4.25),
    ],
    "LTO": [
        (0.00, 1.80), (0.20, 2.35), (0.50, 2.40), (0.80, 2.45), (1.00, 2.70),
    ],
    "NAION": [
        (0.00, 2.00), (0.20, 2.70), (0.50, 3.00), (0.80, 3.30), (1.00, 3.60),
    ],
    "LISULFUR": [
        (0.00, 1.60), (0.30, 2.10), (0.70, 2.10), (1.00, 2.40),
    ],
}


@dataclass(frozen=True)
class CellSpec:
    """Specification of a single lithium-family cell.

    Fields tagged ``[BMS]`` are consumed by the digital BMS simulator
    (``battery_match/bms.py``).
    """

    name: str
    chemistry: str                      # LFP / NMC / NCA / LTO / NAION / LISULFUR
    form_factor: str                    # cylindrical / prismatic / pouch
    nominal_voltage_v: float
    q_nom_ah: float                     # nominal capacity [Ah] [BMS]
    energy_wh: float
    specific_energy_wh_kg: float
    specific_power_w_kg: float
    r0_mohm: float                      # series resistance [mOhm] [BMS]
    r1_mohm: float                      # polarization resistance [mOhm] [BMS]
    c1_f: float                         # polarization capacitance [F] [BMS]
    cycle_life_at_80_dod: int           # cycles to 80% SOH at 80% DoD
    calendar_life_years: float
    cost_per_kwh: float                 # cell cost [USD/kWh]
    mass_kg: float
    max_charge_c: float                 # max charge C-rate
    max_discharge_c: float              # max discharge C-rate
    temp_min_c: float
    temp_max_c: float
    ocv_curve: List[Tuple[float, float]] = field(default_factory=list)  # [BMS]
    self_discharge_per_month: float = 0.02
    thermal_runaway_c: float = 220.0

    def ocv(self, soc: float) -> float:
        """Open-circuit voltage at state-of-charge [0,1] (piecewise linear)."""
        soc = min(1.0, max(0.0, soc))
        curve = self.ocv_curve or DEFAULT_OCV_CURVES.get(
            self.chemistry, DEFAULT_OCV_CURVES["NMC"]
        )
        if soc <= curve[0][0]:
            return curve[0][1]
        if soc >= curve[-1][0]:
            return curve[-1][1]
        for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
            if x0 <= soc <= x1:
                span = x1 - x0
                return y0 if span == 0 else y0 + (soc - x0) / span * (y1 - y0)
        return curve[-1][1]

    def soc_from_ocv(self, v: float) -> float:
        """Inverse OCV: state-of-charge from measured open-circuit voltage [BMS]."""
        curve = self.ocv_curve or DEFAULT_OCV_CURVES.get(
            self.chemistry, DEFAULT_OCV_CURVES["NMC"]
        )
        ys = [p[1] for p in curve]
        xs = [p[0] for p in curve]
        if v <= ys[0]:
            return xs[0]
        if v >= ys[-1]:
            return xs[-1]
        for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
            if y0 <= v <= y1:
                span = y1 - y0
                return x0 if span == 0 else x0 + (v - y0) / span * (x1 - x0)
        return xs[-1]

    def max_charge_current_a(self) -> float:
        return self.max_charge_c * self.q_nom_ah

    def max_discharge_current_a(self) -> float:
        return self.max_discharge_c * self.q_nom_ah


@dataclass(frozen=True)
class PackSpec:
    """A series/parallel pack built from one cell type."""

    name: str
    cell: CellSpec
    series: int
    parallel: int
    nominal_voltage_v: float
    capacity_ah: float
    energy_wh: float
    mass_kg: float
    cost_usd: float
    r0_mohm: float
    max_charge_current_a: float
    max_discharge_current_a: float

    def usable_energy_wh(self, dod: float = 0.90) -> float:
        return self.energy_wh * dod

    def estimated_range_km(self, wh_per_km: float) -> float:
        if wh_per_km <= 0:
            return float("inf")
        return self.usable_energy_wh() / wh_per_km


@dataclass
class CellCatalog:
    """Loadable catalog of cells. Falls back to DEFAULT_CELLS when no file is given."""

    cells: List[CellSpec] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.cells:
            self.cells = list(DEFAULT_CELLS)

    @classmethod
    def from_json(cls, path: str) -> "CellCatalog":
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        cells = [CellSpec(**item) for item in data]
        return cls(cells=cells)

    def all(self) -> List[CellSpec]:
        return list(self.cells)

    def find_by_chemistry(self, chemistry: str) -> Optional[CellSpec]:
        for cell in self.cells:
            if cell.chemistry.upper() == chemistry.upper():
                return cell
        return None

    def build_pack(self, cell: CellSpec, series: int, parallel: int,
                   bms_board_cost_usd: float = 45.0,
                   bms_board_mass_kg: float = 0.6) -> PackSpec:
        series = max(1, int(series))
        parallel = max(1, int(parallel))
        nominal_v = cell.nominal_voltage_v * series
        capacity_ah = cell.q_nom_ah * parallel
        energy_wh = nominal_v * capacity_ah
        mass_kg = cell.mass_kg * series * parallel + bms_board_mass_kg
        cost_usd = (energy_wh / 1000.0) * cell.cost_per_kwh + bms_board_cost_usd
        r0_pack_mohm = cell.r0_mohm * series / parallel
        return PackSpec(
            name=f"{cell.chemistry} {series}s{parallel}p",
            cell=cell,
            series=series,
            parallel=parallel,
            nominal_voltage_v=nominal_v,
            capacity_ah=capacity_ah,
            energy_wh=energy_wh,
            mass_kg=mass_kg,
            cost_usd=cost_usd,
            r0_mohm=r0_pack_mohm,
            max_charge_current_a=cell.max_charge_current_a() * parallel,
            max_discharge_current_a=cell.max_discharge_current_a() * parallel,
        )


# --------------------------------------------------------------------------- #
# Default cell catalog (illustrative values — replace with datasheet numbers)
# --------------------------------------------------------------------------- #
DEFAULT_CELLS: List[CellSpec] = [
    CellSpec(
        name="LFP 3.2V 60Ah prismatic",
        chemistry="LFP", form_factor="prismatic",
        nominal_voltage_v=3.2, q_nom_ah=60.0, energy_wh=192.0,
        specific_energy_wh_kg=150.0, specific_power_w_kg=350.0,
        r0_mohm=0.8, r1_mohm=0.30, c1_f=2000.0,
        cycle_life_at_80_dod=3000, calendar_life_years=10.0,
        cost_per_kwh=110.0, mass_kg=1.28,
        max_charge_c=1.0, max_discharge_c=2.0,
        temp_min_c=-20.0, temp_max_c=60.0,
    ),
    CellSpec(
        name="NMC 3.6V 55Ah cylindrical",
        chemistry="NMC", form_factor="cylindrical",
        nominal_voltage_v=3.6, q_nom_ah=55.0, energy_wh=198.0,
        specific_energy_wh_kg=230.0, specific_power_w_kg=600.0,
        r0_mohm=0.6, r1_mohm=0.25, c1_f=1500.0,
        cycle_life_at_80_dod=1500, calendar_life_years=8.0,
        cost_per_kwh=130.0, mass_kg=0.86,
        max_charge_c=1.0, max_discharge_c=3.0,
        temp_min_c=-20.0, temp_max_c=55.0,
    ),
    CellSpec(
        name="NCA 3.6V 50Ah cylindrical",
        chemistry="NCA", form_factor="cylindrical",
        nominal_voltage_v=3.6, q_nom_ah=50.0, energy_wh=180.0,
        specific_energy_wh_kg=250.0, specific_power_w_kg=700.0,
        r0_mohm=0.7, r1_mohm=0.28, c1_f=1400.0,
        cycle_life_at_80_dod=1200, calendar_life_years=7.0,
        cost_per_kwh=145.0, mass_kg=0.72,
        max_charge_c=0.8, max_discharge_c=3.0,
        temp_min_c=-20.0, temp_max_c=50.0,
    ),
    CellSpec(
        name="LTO 2.4V 40Ah prismatic",
        chemistry="LTO", form_factor="prismatic",
        nominal_voltage_v=2.4, q_nom_ah=40.0, energy_wh=96.0,
        specific_energy_wh_kg=90.0, specific_power_w_kg=3500.0,
        r0_mohm=0.4, r1_mohm=0.15, c1_f=5000.0,
        cycle_life_at_80_dod=7000, calendar_life_years=15.0,
        cost_per_kwh=220.0, mass_kg=1.07,
        max_charge_c=4.0, max_discharge_c=10.0,
        temp_min_c=-30.0, temp_max_c=60.0,
    ),
    CellSpec(
        name="Na-ion 3.0V 45Ah prismatic",
        chemistry="NAION", form_factor="prismatic",
        nominal_voltage_v=3.0, q_nom_ah=45.0, energy_wh=135.0,
        specific_energy_wh_kg=145.0, specific_power_w_kg=400.0,
        r0_mohm=1.0, r1_mohm=0.40, c1_f=1200.0,
        cycle_life_at_80_dod=3500, calendar_life_years=10.0,
        cost_per_kwh=85.0, mass_kg=0.93,
        max_charge_c=1.0, max_discharge_c=2.0,
        temp_min_c=-30.0, temp_max_c=60.0,
    ),
    CellSpec(
        name="Li-S 2.1V 30Ah pouch (emerging)",
        chemistry="LISULFUR", form_factor="pouch",
        nominal_voltage_v=2.1, q_nom_ah=30.0, energy_wh=63.0,
        specific_energy_wh_kg=400.0, specific_power_w_kg=150.0,
        r0_mohm=2.0, r1_mohm=0.80, c1_f=800.0,
        cycle_life_at_80_dod=300, calendar_life_years=3.0,
        cost_per_kwh=100.0, mass_kg=0.16,
        max_charge_c=0.5, max_discharge_c=1.0,
        temp_min_c=-10.0, temp_max_c=45.0,
    ),
]