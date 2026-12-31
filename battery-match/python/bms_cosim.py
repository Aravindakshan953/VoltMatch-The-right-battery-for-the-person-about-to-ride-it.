from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

# Make the parent package importable when run as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rtl_model import BmsTopModel, BmsSample
from battery_match.cells import CellCatalog
from battery_match.inventory import BatteryPackInstance, StationInventory, build_sample_inventory
from battery_match.driver import DriverProfile, estimate_duty_cycle
from battery_match.matcher import BatteryMatcher
from battery_match.swap_decision import decide_swap, SwapDecision

SAMPLE_PERIOD_S = 0.1
MA_S_PER_AH = 3.6e6            # mA·s per Ah
NUM_CELLS = 96
CELL_Q_AH = 60
NOMINAL_VIN_MV = 3650
LOADED_THRESHOLD_MA = 5000     # currents above this are used for R0 estimation
PACK_CONFIGS: dict[str, tuple[int, int]] = {
    "NMC": (96, 1),
    "LFP": (100, 1),
    "NCA": (96, 1),
    "NAION": (128, 1),
    "LTO": (128, 1),
}
ALTERNATE_STATION_IDS = ("ST-B", "ST-C")
DEFAULT_DRIVER = "Highway Road Warrior"


def _clamp(x: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, x))


def _sample_count(duration_s: float) -> int:
    return int(duration_s / SAMPLE_PERIOD_S)


# --- Drive cycles: (vin_mv, i_ma) samples ------------------------------------

def urban_drive_cycle(duration_s: float = 60.0) -> list[tuple[int, int]]:
    """Current -30 A (regen) to +80 A (accel), sinusoidal."""
    out = []
    for k in range(_sample_count(duration_s)):
        phase = (k * 0.05) % (2 * math.pi)
        i_ma = int(25_000 + 55_000 * math.sin(phase))
        vin = NOMINAL_VIN_MV + int(50 * math.sin(phase * 0.5))
        out.append((vin, i_ma))
    return out


def highway_drive_cycle(duration_s: float = 60.0) -> list[tuple[int, int]]:
    """Linear voltage sag with ~100 A sustained draw."""
    n = _sample_count(duration_s)
    denom = max(n - 1, 1)
    return [
        (3700 - int(400 * k / denom), 100_000 + int(5_000 * math.sin(k * 0.1)))
        for k in range(n)
    ]


# --- SoH estimation -----------------------------------------------------------

def estimate_soh_from_bms(trace: list[BmsSample],
                          nominal_q_ah: float = CELL_Q_AH,
                          r0_mohm_new: float = 0.6) -> tuple[float, float]:
    """Return (state of health in [0.5, 1.0], estimated R0 in mOhm)."""
    if not trace:
        return 1.0, r0_mohm_new

    # Throughput -> equivalent full cycles -> cycle-fade penalty
    total_q_ah = sum(abs(s.i_mA) * SAMPLE_PERIOD_S for s in trace) / MA_S_PER_AH
    cycle_equiv = total_q_ah / (2.0 * nominal_q_ah)
    soh_cycle = max(0.5, 1.0 - 0.00015 * cycle_equiv * 100.0)

    # Resistance from IR drop under load (mV/A == mOhm)
    loaded = [s for s in trace if abs(s.i_mA) > LOADED_THRESHOLD_MA]
    if loaded:
        avg_ir_drop_mv = sum(abs(s.vin_mv - NOMINAL_VIN_MV) for s in loaded) / len(loaded)
        avg_i_a = sum(abs(s.i_mA) for s in loaded) / len(loaded) / 1000.0
        r_est_mohm = avg_ir_drop_mv / max(avg_i_a, 0.1)
    else:
        r_est_mohm = r0_mohm_new

    # Logarithmic resistance penalty
    r_gain = r_est_mohm / max(r0_mohm_new, 0.1)
    soh_resistance = max(0.5, 1.0 - 0.08 * math.log10(max(r_gain, 1.0)))

    return min(soh_cycle, soh_resistance), r_est_mohm


# --- RTL simulation -----------------------------------------------------------

@dataclass(frozen=True)
class RtlResult:
    n_samples: int
    trace: list[BmsSample]
    final_soc_permille: float
    balance_events: int
    soh: float
    r0_mohm: float


def simulate_rtl(cycle_type: str, duration_s: float) -> RtlResult:
    drive = urban_drive_cycle if cycle_type == "urban" else highway_drive_cycle
    samples = drive(duration_s)

    model = BmsTopModel(n_cells=NUM_CELLS, cell_q_ah=CELL_Q_AH,
                        sample_period_s=SAMPLE_PERIOD_S)
    trace = model.run(samples)
    soh, r0_mohm = estimate_soh_from_bms(trace)

    return RtlResult(
        n_samples=len(samples),
        trace=trace,
        final_soc_permille=model.final_soc(),
        balance_events=model.balance_events(),
        soh=soh,
        r0_mohm=r0_mohm,
    )


# --- Inventory ----------------------------------------------------------------

def build_pack_instances(catalog: CellCatalog, station_id: str,
                         rtl: RtlResult) -> list[BatteryPackInstance]:
    soc = rtl.final_soc_permille / 1000
    packs: list[BatteryPackInstance] = []

    for i, chem in enumerate(PACK_CONFIGS):
        cell = catalog.find_by_chemistry(chem)
        if cell is None:
            continue
        series, parallel = PACK_CONFIGS[chem]
        packs.append(BatteryPackInstance(
            serial=f"RTL-{chem}-{i + 1:03d}",
            cell=cell,
            station_id=station_id,
            series=series,
            parallel=parallel,
            soh=round(_clamp(rtl.soh - 0.05 * i, 0.5, 1.0), 2),
            cycle_count=int(500 + 200 * i + rtl.balance_events),
            internal_resistance_mohm=round(rtl.r0_mohm, 1),
            soc=round(_clamp(soc - 0.05 * i, 0.2, 1.0), 2),
        ))
    return packs


def build_station_inventory(packs: list[BatteryPackInstance],
                            station_id: str) -> StationInventory:
    station = StationInventory(station_id=station_id, station_name="RTL Test Station")
    for pack in packs:
        station.add(pack)
    return station


# --- Reporting ----------------------------------------------------------------

def _print_banner(title: str) -> None:
    print("=" * 72)
    print(f" {title}")
    print("=" * 72)


def _print_rtl_summary(cycle_type: str, duration_s: float, rtl: RtlResult) -> None:
    _print_banner("RTL BMS Simulation (golden model of rtl/bms_top.sv)")
    print(f" Drive cycle:    {cycle_type}, {duration_s:.0f} s, {rtl.n_samples} samples")
    print(f" Final SoC:      {rtl.final_soc_permille / 1000:.1%}")
    print(f" Balance events: {rtl.balance_events}")
    print(f" Est. SoH:       {rtl.soh:.1%}")
    print(f" Est. R0:        {rtl.r0_mohm:.1f} mOhm")
    if rtl.trace:
        last = rtl.trace[-1]
        print(f" Last sample:    vin={last.vin_mv} mV  i={last.i_mA} mA  "
              f"adc={last.adc_code}  sw_on={last.sw_on}")


def _print_decision(result: SwapDecision) -> None:
    print("\n Swap Decision (Python ML matcher)")
    print("-" * 72)
    print(f" Decision:   {result.decision.value.upper()}")
    print(f" Reason:     {result.reason}")
    if result.selected_pack:
        p = result.selected_pack
        print(f" Selected:   {p.serial} — {p.cell.chemistry} — "
              f"SoH {p.soh:.0%} — SoC {p.soc:.0%} — {p.series}s{p.parallel}p")
        print(f" Projected:  {result.projected_range_km:.0f} km vs "
              f"{result.trip_need_km:.0f} km needed (margin {result.margin_km:+.0f} km)")
    if result.charge_time_min is not None:
        print(f" Charge:     {result.charge_time_min:.0f} min before issue")
    if result.alternate_stations:
        print(f" Alternates: {', '.join(result.alternate_stations)}")


def _pack_report(pack: BatteryPackInstance, wh_per_km: float) -> dict:
    return {
        "serial": pack.serial,
        "chemistry": pack.cell.chemistry,
        "config": f"{pack.series}s{pack.parallel}p",
        "soh": pack.soh,
        "soc": pack.soc,
        "cycle_count": pack.cycle_count,
        "r0_mohm": pack.effective_r0_mohm,
        "projected_range_km": round(pack.projected_range_km(wh_per_km), 1),
    }


def build_report(station_id: str, cycle_type: str, duration_s: float,
                 rtl: RtlResult, packs: list[BatteryPackInstance],
                 wh_per_km: float, result: SwapDecision) -> dict:
    return {
        "rtl_simulation": {
            "cycle_type": cycle_type,
            "duration_s": duration_s,
            "final_soc_permille": rtl.final_soc_permille,
            "final_soc_pct": round(rtl.final_soc_permille / 1000, 4),
            "balance_events": rtl.balance_events,
            "estimated_soh": round(rtl.soh, 4),
            "estimated_r0_mohm": round(rtl.r0_mohm, 2),
            "samples": len(rtl.trace),
        },
        "inventory": {
            "station_id": station_id,
            "packs": [_pack_report(p, wh_per_km) for p in packs],
        },
        "swap_decision": result.to_dict(),
    }


# --- Orchestration ------------------------------------------------------------

def run_cosim(driver: DriverProfile,
              station_id: str = "ST-A",
              drive_cycle_s: float = 60.0,
              cycle_type: str = "highway",
              min_soh: float = 0.70,
              min_soc: float = 0.25,
              out_json: str | None = None) -> dict:
    """Run RTL simulation -> build inventory -> run swap decision."""
    # 1. RTL simulation
    rtl = simulate_rtl(cycle_type, drive_cycle_s)
    _print_rtl_summary(cycle_type, drive_cycle_s, rtl)

    # 2. Inventory from measured RTL health
    catalog = CellCatalog()
    packs = build_pack_instances(catalog, station_id, rtl)
    station = build_station_inventory(packs, station_id)
    print(f"\n Built inventory: {len(packs)} packs at {station_id} "
          f"(health from RTL trace)")

    # 3. Python ML swap decision
    matcher = BatteryMatcher(catalog)
    inventory = build_sample_inventory(catalog)
    alternates = [inventory[sid] for sid in ALTERNATE_STATION_IDS]

    duty = estimate_duty_cycle(driver)
    result = decide_swap(
        driver, station, matcher,
        min_soh=min_soh, min_soc=min_soc,
        alternate_stations=alternates,
    )
    _print_decision(result)

    # 4. Merge RTL + ML into one report
    report = build_report(station_id, cycle_type, drive_cycle_s,
                          rtl, packs, duty.wh_per_km, result)

    if out_json:
        Path(out_json).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\n Report written to {out_json}")

    return report


# --- CLI ----------------------------------------------------------------------

DRIVER_PROFILES: dict[str, DriverProfile] = {
    "Urban Commuter": DriverProfile(
        name="Urban Commuter", daily_km=40, avg_speed_kmh=30,
        highway_fraction=0.15, climate="temperate", terrain="flat",
        charging_access="home", budget_usd=18000, payload_kg=75,
        min_range_km=120, priority="cost", years_ownership=6,
    ),
    "Highway Road Warrior": DriverProfile(
        name="Highway Road Warrior", daily_km=180, avg_speed_kmh=90,
        highway_fraction=0.80, climate="hot", terrain="hilly",
        charging_access="public_only", budget_usd=38000, payload_kg=90,
        min_range_km=350, priority="range", years_ownership=8,
    ),
    "Ride-Hailing Driver": DriverProfile(
        name="Ride-Hailing Driver", daily_km=220, avg_speed_kmh=40,
        highway_fraction=0.30, climate="temperate", terrain="flat",
        charging_access="home", budget_usd=26000, payload_kg=80,
        min_range_km=250, priority="longevity", years_ownership=5,
    ),
    "Hilly Cold-Climate Driver": DriverProfile(
        name="Hilly Cold-Climate Driver", daily_km=60, avg_speed_kmh=35,
        highway_fraction=0.20, climate="cold", terrain="mountain",
        charging_access="home", budget_usd=22000, payload_kg=75,
        min_range_km=150, priority="balanced", years_ownership=8,
    ),
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="VoltMatch RTL + Python ML co-simulation"
    )
    parser.add_argument("--driver", default=DEFAULT_DRIVER,
                        help="Driver profile name")
    parser.add_argument("--station", default="ST-A", help="Station ID")
    parser.add_argument("--cycle", default="highway",
                        choices=["highway", "urban"], help="Drive cycle type")
    parser.add_argument("--duration", type=float, default=60.0,
                        help="Drive cycle duration in seconds")
    parser.add_argument("--min-soh", type=float, default=0.70)
    parser.add_argument("--min-soc", type=float, default=0.25)
    parser.add_argument("--out", default=None, help="Write report JSON")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    driver = DRIVER_PROFILES.get(args.driver, DRIVER_PROFILES[DEFAULT_DRIVER])

    run_cosim(
        driver,
        station_id=args.station,
        drive_cycle_s=args.duration,
        cycle_type=args.cycle,
        min_soh=args.min_soh,
        min_soc=args.min_soc,
        out_json=args.out,
    )


if __name__ == "__main__":
    main()