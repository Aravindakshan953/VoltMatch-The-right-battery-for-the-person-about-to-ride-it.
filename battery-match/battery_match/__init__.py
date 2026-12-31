"""VoltMatch — right battery for the right driver.

Digital-VLSI-informed battery matching + BMS simulation starter kit
for Hacksmart 2.0 (batterysmart).
"""

__version__ = "0.1.0"

from .cells import CellSpec, PackSpec, CellCatalog
from .driver import DriverProfile, DutyCycle, estimate_duty_cycle
from .matcher import BatteryMatcher, Recommendation
from .bms import PackSim, AdcSpec, BalancingSpec, ThermalSpec
from .degradation import project_soh, cycle_wear, calendar_wear
from .tco import compute_tco, TcoResult
from .inventory import BatteryPackInstance, StationInventory, build_sample_inventory
from .swap_decision import SwapDecision, SwapResult, decide_swap

__all__ = [
    "CellSpec", "PackSpec", "CellCatalog",
    "DriverProfile", "DutyCycle", "estimate_duty_cycle",
    "BatteryMatcher", "Recommendation",
    "PackSim", "AdcSpec", "BalancingSpec", "ThermalSpec",
    "project_soh", "cycle_wear", "calendar_wear",
    "compute_tco", "TcoResult",
    "BatteryPackInstance", "StationInventory", "build_sample_inventory",
    "SwapDecision", "SwapResult", "decide_swap",
]