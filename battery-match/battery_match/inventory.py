"""Swap-station battery inventory with per-pack health tracking.

Every physical pack is a ``BatteryPackInstance`` with its own measured
SoH, cycle count, internal resistance and current SoC — so the swap
decision can distinguish two packs of the same chemistry that have aged
differently.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from .cells import CellSpec, CellCatalog


@dataclass
class BatteryPackInstance:
    """A single physical battery pack at a swap station.

    A pack is ``series`` cells in series and ``parallel`` such strings in
    parallel, built from one cell chemistry. ``soh`` is the measured state
    of health (1.0 = new). ``internal_resistance_mohm``, if measured by the
    BMS, overrides the datasheet R0. ``soc`` is the pack's present charge
    level (0-1).
    """

    serial: str
    cell: CellSpec
    station_id: str
    series: int = 1
    parallel: int = 1
    soh: float = 1.0
    cycle_count: int = 0
    internal_resistance_mohm: Optional[float] = None
    soc: float = 1.0
    last_swap_ts: Optional[float] = None
    manufacturer_date_ts: Optional[float] = None

    def __post_init__(self) -> None:
        self.series = max(1, int(self.series))
        self.parallel = max(1, int(self.parallel))
        self.soh = min(1.0, max(0.0, self.soh))
        self.soc = min(1.0, max(0.0, self.soc))

    @property
    def nominal_voltage_v(self) -> float:
        return self.cell.nominal_voltage_v * self.series

    @property
    def capacity_ah(self) -> float:
        return self.cell.q_nom_ah * self.parallel

    @property
    def energy_wh(self) -> float:
        return self.nominal_voltage_v * self.capacity_ah

    @property
    def effective_capacity_wh(self) -> float:
        """Usable nameplate energy, de-rated by measured health."""
        return self.energy_wh * self.soh

    @property
    def effective_r0_mohm(self) -> float:
        """Pack series resistance: cells scale series/parallel."""
        cell_r0 = (self.internal_resistance_mohm
                   if self.internal_resistance_mohm is not None
                   else self.cell.r0_mohm)
        return cell_r0 * self.series / self.parallel

    @property
    def effective_r0_mohm(self) -> float:
        """Measured series resistance, falling back to datasheet value."""
        if self.internal_resistance_mohm is not None:
            return self.internal_resistance_mohm
        return self.cell.r0_mohm

    def projected_range_km(self, wh_per_km: float, dod: float = 0.90) -> float:
        """Range this pack can deliver right now at its actual SoC and SoH."""
        if wh_per_km <= 0:
            return float("inf")
        usable_wh = self.effective_capacity_wh * dod * self.soc
        return usable_wh / wh_per_km

    def remaining_cycle_life_fraction(self) -> float:
        """Fraction of datasheet cycle life remaining (0 = worn out)."""
        if self.cell.cycle_life_at_80_dod <= 0:
            return 1.0
        return max(0.0, 1.0 - self.cycle_count / self.cell.cycle_life_at_80_dod)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["cell"] = asdict(self.cell)
        d["cell"]["ocv_curve"] = [list(p) for p in self.cell.ocv_curve]
        return d

    @classmethod
    def from_dict(cls, d: dict, catalog: CellCatalog) -> "BatteryPackInstance":
        cell: Optional[CellSpec] = None
        for c in catalog.all():
            if c.name == d.get("cell_name") or c.chemistry == d.get("cell_chemistry"):
                cell = c
                break
        if cell is None:
            cell = catalog.all()[0]
        ocv = d.get("cell", {}).get("ocv_curve")
        if ocv is not None:
            # ocv_curve is only informational here; the catalog cell already has it.
            pass
        return cls(
            serial=d["serial"],
            cell=cell,
            station_id=d["station_id"],
            series=d.get("series", 1),
            parallel=d.get("parallel", 1),
            soh=d.get("soh", 1.0),
            cycle_count=d.get("cycle_count", 0),
            internal_resistance_mohm=d.get("internal_resistance_mohm"),
            soc=d.get("soc", 1.0),
            last_swap_ts=d.get("last_swap_ts"),
            manufacturer_date_ts=d.get("manufacturer_date_ts"),
        )


@dataclass
class StationInventory:
    """All packs currently at one swap station."""

    station_id: str
    station_name: str = ""
    packs: List[BatteryPackInstance] = field(default_factory=list)

    def available(self, min_soh: float = 0.70, min_soc: float = 0.25) -> List[BatteryPackInstance]:
        """Packs healthy and charged enough to be considered for issue."""
        return [
            p for p in self.packs
            if p.soh >= min_soh and p.soc >= min_soc
        ]

    def add(self, pack: BatteryPackInstance) -> None:
        self.packs.append(pack)

    def remove(self, serial: str) -> Optional[BatteryPackInstance]:
        for i, p in enumerate(self.packs):
            if p.serial == serial:
                return self.packs.pop(i)
        return None

    def find(self, serial: str) -> Optional[BatteryPackInstance]:
        for p in self.packs:
            if p.serial == serial:
                return p
        return None

    def to_dict(self) -> dict:
        return {
            "station_id": self.station_id,
            "station_name": self.station_name,
            "packs": [p.to_dict() for p in self.packs],
        }

    @classmethod
    def from_dict(cls, d: dict, catalog: CellCatalog) -> "StationInventory":
        inv = cls(station_id=d["station_id"], station_name=d.get("station_name", ""))
        for pd in d.get("packs", []):
            inv.add(BatteryPackInstance.from_dict(pd, catalog))
        return inv


def build_sample_inventory(catalog: CellCatalog) -> Dict[str, StationInventory]:
    """Build a few sample stations with mixed-age packs (deterministic)."""

    import random
    random.seed(42)

    stations: Dict[str, StationInventory] = {}

    # Typical swap-pack configurations (series x parallel) by chemistry
    PACK_CONFIG = {
        "NMC": (96, 1),     # ~345 V, ~19 kWh
        "LFP": (100, 1),    # ~320 V, ~19 kWh
        "NCA": (96, 1),
        "NAION": (128, 1),  # ~384 V
        "LTO": (128, 1),    # ~307 V
        "LISULFUR": (128, 1),
    }

    def _pack_config(chem: str):
        return PACK_CONFIG.get(chem, (96, 1))

    # --- Station A: mixed health ---------------------------------------
    st_a = StationInventory(station_id="ST-A", station_name="Connaught Place")
    for i, (chem, soh, cycles, soc) in enumerate([
        ("NMC", 0.95, 300, 1.00),
        ("NMC", 0.85, 900, 0.95),
        ("LFP", 0.90, 1200, 1.00),
        ("LFP", 0.65, 2800, 0.80),   # below min SoH threshold
        ("NMC", 0.78, 1400, 0.30),   # low SoC
    ]):
        cell = catalog.find_by_chemistry(chem)
        if cell:
            s, p = _pack_config(chem)
            st_a.add(BatteryPackInstance(
                serial=f"STA-{i+1:03d}",
                cell=cell,
                station_id="ST-A",
                series=s,
                parallel=p,
                soh=soh,
                cycle_count=cycles,
                soc=soc,
                last_swap_ts=time.time() - 86400 * (i + 1),
            ))
    stations["ST-A"] = st_a

    # --- Station B: mostly healthy NMC ---------------------------------
    st_b = StationInventory(station_id="ST-B", station_name="Nehru Place")
    for i in range(5):
        cell = catalog.find_by_chemistry("NMC")
        if cell:
            s, p = _pack_config("NMC")
            st_b.add(BatteryPackInstance(
                serial=f"STB-{i+1:03d}",
                cell=cell,
                station_id="ST-B",
                series=s,
                parallel=p,
                soh=round(0.88 + 0.02 * i, 2),
                cycle_count=400 + i * 100,
                soc=round(0.90 - 0.05 * i, 2),
            ))
    stations["ST-B"] = st_b

    # --- Station C: aging LFP fleet ------------------------------------
    st_c = StationInventory(station_id="ST-C", station_name="Karol Bagh")
    for i in range(4):
        cell = catalog.find_by_chemistry("LFP")
        if cell:
            s, p = _pack_config("LFP")
            st_c.add(BatteryPackInstance(
                serial=f"STC-{i+1:03d}",
                cell=cell,
                station_id="ST-C",
                series=s,
                parallel=p,
                soh=round(0.75 - 0.05 * i, 2),
                cycle_count=2000 + i * 300,
                soc=0.95,
            ))
    stations["ST-C"] = st_c

    return stations