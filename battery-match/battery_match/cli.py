"""Command-line interface for VoltMatch."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from .cells import CellCatalog
from .driver import DriverProfile, estimate_duty_cycle
from .matcher import BatteryMatcher
from .bms import PackSim, AdcSpec, BalancingSpec, ThermalSpec
from .tco import compute_tco
from .inventory import build_sample_inventory, StationInventory
from .swap_decision import SwapDecision, decide_swap

CELL_CHOICES = ["LFP", "NMC", "NCA", "LTO", "NAION", "LISULFUR"]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="voltmatch", description="Right battery for the right driver"
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="run built-in demo")
    p_demo.add_argument("--cells", default=None, help="optional cells.json path")
    p_demo.add_argument("--drivers", default=None, help="optional drivers.json path")
    p_demo.add_argument("--top", type=int, default=5)
    p_demo.add_argument(
        "--hours", type=float, default=2.0, help="BMS validation hours"
    )

    p_match = sub.add_parser("match", help="match drivers to battery packs")
    p_match.add_argument("--drivers", required=True, help="drivers.json path")
    p_match.add_argument("--cells", default=None, help="optional cells.json path")
    p_match.add_argument("--top", type=int, default=5)
    p_match.add_argument(
        "--priority", default="balanced",
        choices=["balanced", "range", "cost", "longevity", "performance"],
    )
    p_match.add_argument("--out", default=None, help="write results JSON")

    p_bms = sub.add_parser("bms", help="run BMS simulation on a pack")
    p_bms.add_argument("--cell", required=True, choices=CELL_CHOICES)
    p_bms.add_argument("--series", type=int, default=96)
    p_bms.add_argument("--parallel", type=int, default=2)
    p_bms.add_argument("--hours", type=float, default=2.0)
    p_bms.add_argument("--current", type=float, default=50.0)
    p_bms.add_argument("--cycles", type=int, default=1)
    p_bms.add_argument("--ambient", type=float, default=25.0)

    p_tco = sub.add_parser("tco", help="total cost of ownership")
    p_tco.add_argument("--cell", required=True, choices=CELL_CHOICES)
    p_tco.add_argument("--series", type=int, default=96)
    p_tco.add_argument("--parallel", type=int, default=2)
    p_tco.add_argument("--wh-per-km", type=float, default=180.0)
    p_tco.add_argument("--daily-km", type=float, default=100.0)
    p_tco.add_argument("--years", type=int, default=8)
    p_tco.add_argument("--km-per-year", type=float, default=15000.0)
    p_tco.add_argument("--electricity", type=float, default=0.15)

    p_swap = sub.add_parser("swap", help="decide which battery to issue at a swap station")
    p_swap.add_argument("--station", default="ST-A", help="station id (sample: ST-A, ST-B, ST-C)")
    p_swap.add_argument("--cells", default=None, help="optional cells.json path")
    p_swap.add_argument("--driver", default="Highway Road Warrior", help="driver name from data/drivers.json")
    p_swap.add_argument("--drivers", default=None, help="drivers.json path (uses built-in sample if omitted)")
    p_swap.add_argument("--min-soh", type=float, default=0.70)
    p_swap.add_argument("--min-soc", type=float, default=0.25)
    p_swap.add_argument("--warning-margin", type=float, default=0.10)
    p_swap.add_argument("--charge-power-kw", type=float, default=7.0)
    p_swap.add_argument("--out", default=None, help="write result JSON")

    return p


def _load_cells(path: Optional[str]) -> CellCatalog:
    if path:
        return CellCatalog.from_json(path)
    return CellCatalog()


def _load_drivers(path: str) -> List[DriverProfile]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return [DriverProfile(**item) for item in data]


def _sample_drivers() -> List[DriverProfile]:
    return [
        DriverProfile(
            name="Urban Commuter", daily_km=40, avg_speed_kmh=30,
            highway_fraction=0.15, climate="temperate", terrain="flat",
            charging_access="home", budget_usd=18000, payload_kg=75,
            min_range_km=120, priority="cost", years_ownership=6,
        ),
        DriverProfile(
            name="Highway Road Warrior", daily_km=180, avg_speed_kmh=90,
            highway_fraction=0.80, climate="hot", terrain="hilly",
            charging_access="public_only", budget_usd=38000, payload_kg=90,
            min_range_km=350, priority="range", years_ownership=8,
        ),
        DriverProfile(
            name="Ride-Hailing Driver", daily_km=220, avg_speed_kmh=40,
            highway_fraction=0.30, climate="temperate", terrain="flat",
            charging_access="home", budget_usd=26000, payload_kg=80,
            min_range_km=250, priority="longevity", years_ownership=5,
        ),
        DriverProfile(
            name="Hilly Cold-Climate Driver", daily_km=60, avg_speed_kmh=35,
            highway_fraction=0.20, climate="cold", terrain="mountain",
            charging_access="home", budget_usd=22000, payload_kg=75,
            min_range_km=150, priority="balanced", years_ownership=8,
        ),
    ]


def _format_rec(r) -> str:
    b = r.breakdown
    lines = [
        f"  #{r.rank} {r.pack.cell.chemistry} {r.pack.series}s{r.pack.parallel}p  "
        f"score {b.total:.2f}",
        f"      ≈{r.est_range_km:.0f} km range  |  pack ≈${r.est_pack_cost_usd:,.0f}  |  "
        f"TCO ≈${r.est_tco_usd:,.0f}  |  ${r.cost_per_km_usd:.2f}/km",
        f"      {'; '.join(b.reasons[:3])}",
        f"      subscores: range {b.range_score:.2f}  cost {b.cost_score:.2f}  "
        f"longevity {b.longevity_score:.2f}  performance {b.performance_score:.2f}  "
        f"weight {b.weight_score:.2f}  climate {b.climate_score:.2f}  "
        f"charging {b.charging_score:.2f}",
    ]
    return "\n".join(lines)


def cmd_demo(args) -> int:
    catalog = _load_cells(args.cells)
    matcher = BatteryMatcher(catalog)
    drivers = _load_drivers(args.drivers) if args.drivers else _sample_drivers()

    print("=" * 70)
    print(" VoltMatch — right battery for the right driver (Hacksmart 2.0 demo)")
    print("=" * 70)
    for d in drivers:
        recs = matcher.match(d, top_n=args.top)
        print(f"\nDriver: {d.name} — {d.daily_km:.0f} km/day, {d.avg_speed_kmh:.0f} km/h, "
              f"{d.climate}, {d.terrain}, charging: {d.charging_access}")
        if not recs:
            print("  No feasible pack found.")
            continue
        for r in recs:
            print(_format_rec(r))

    # ---- BMS validation of the top pick for the first driver ---------
    if drivers:
        recs = matcher.match(drivers[0], top_n=1)
        if recs:
            r = recs[0]
            pack = r.pack
            duty = estimate_duty_cycle(drivers[0])
            pack_current_a = duty.avg_power_w / pack.nominal_voltage_v
            sim = PackSim(pack, ambient_c=30.0,
                          balancing=BalancingSpec(mode="passive"))
            profile = [(3600.0, pack_current_a)] * int(args.hours)
            sim.run(profile)
            s = sim.summary()
            print(f"\n--- BMS validation: {drivers[0].name} on {pack.cell.chemistry} "
                  f"{pack.series}s{pack.parallel}p ({args.hours} h @ {pack_current_a:.1f} A) ---")
            print(f"  SoC window: {s['soc_min']:.2f} - {s['soc_max']:.2f}  "
                  f"(spread {s['spread_final']:.2%})")
            print(f"  Max cell temperature: {s['temp_max_c']:.1f} °C")
            print(f"  Balancing events: {s['balancing_events']}  "
                  f"Energy out: {s['energy_out_wh']:.0f} Wh")
    print("\nDemo complete. Try: python3 -m battery_match match --drivers data/drivers.json")
    return 0


def cmd_match(args) -> int:
    catalog = _load_cells(args.cells)
    drivers = _load_drivers(args.drivers)
    matcher = BatteryMatcher(catalog)
    results = {}
    for d in drivers:
        recs = matcher.match(d, top_n=args.top, priority=args.priority)
        results[d.name] = [
            {
                "rank": r.rank,
                "pack": r.pack.name,
                "chemistry": r.pack.cell.chemistry,
                "config": f"{r.pack.series}s{r.pack.parallel}p",
                "score": round(r.breakdown.total, 4),
                "est_range_km": round(r.est_range_km, 1),
                "est_pack_cost_usd": round(r.est_pack_cost_usd, 2),
                "est_tco_usd": round(r.est_tco_usd, 2),
                "cost_per_km_usd": round(r.cost_per_km_usd, 3),
                "reasons": r.breakdown.reasons,
            }
            for r in recs
        ]
    output = json.dumps(results, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(output)
        print(f"Wrote {args.out}")
    else:
        print(output)
    return 0


def cmd_bms(args) -> int:
    catalog = CellCatalog()
    cell = catalog.find_by_chemistry(args.cell)
    if cell is None:
        print(f"Unknown cell: {args.cell}", file=sys.stderr)
        return 1
    pack = catalog.build_pack(cell, args.series, args.parallel)
    sim = PackSim(pack, ambient_c=args.ambient)
    profile = [(args.hours * 3600.0, args.current)]
    sim.run(profile)
    s = sim.summary()
    print(f"BMS simulation — {pack.name}, {args.hours} h @ {args.current} A, "
          f"ambient {args.ambient} °C")
    print(f"  SoC window: {s['soc_min']:.4f} - {s['soc_max']:.4f} "
          f"(spread {s['spread_final']:.4%})")
    print(f"  Max cell temperature: {s['temp_max_c']:.2f} °C")
    print(f"  Balancing events: {s['balancing_events']}")
    print(f"  Energy out: {s['energy_out_wh']:.1f} Wh  "
          f"avg SoC: {s['avg_soc']:.4f}")
    if args.cycles > 1:
        summaries = sim.cycles(profile, args.cycles, avg_temp_c=args.ambient)
        last = summaries[-1]
        print(f"  After {args.cycles} cycles: SoH {last['soh']:.3f}, "
              f"spread {last['spread_final']:.4%}, temp {last['temp_max_c']:.2f} °C")
    return 0


def cmd_tco(args) -> int:
    catalog = CellCatalog()
    cell = catalog.find_by_chemistry(args.cell)
    if cell is None:
        print(f"Unknown cell: {args.cell}", file=sys.stderr)
        return 1
    pack = catalog.build_pack(cell, args.series, args.parallel)
    duty = estimate_duty_cycle(DriverProfile(
        name="tco", daily_km=args.daily_km, avg_speed_kmh=50.0,
    ))
    duty.wh_per_km = args.wh_per_km
    duty.daily_energy_wh = args.wh_per_km * args.daily_km
    duty.required_pack_energy_wh = duty.daily_energy_wh * 1.25 / 0.85
    tco = compute_tco(
        pack, duty, args.years, args.km_per_year, args.electricity,
        cycle_life_years=cell.cycle_life_at_80_dod / max(365.0, 1.0),
        calendar_life_years=cell.calendar_life_years,
    )
    print(f"TCO — {pack.name} over {args.years} yrs / {args.km_per_year:,.0f} km/yr")
    print(f"  Pack cost:        ${tco.pack_cost_usd:,.2f}")
    print(f"  Pack life:        {tco.life_years:.1f} yrs, replacements: {tco.replacements}")
    print(f"  Replacement cost: ${tco.replacement_cost_usd:,.2f}")
    print(f"  Energy cost:      ${tco.energy_cost_usd:,.2f}")
    print(f"  Total:            ${tco.total_usd:,.2f}  "
          f"({tco.cost_per_km:.3f} USD/km)")
    return 0


def cmd_swap(args) -> int:
    catalog = _load_cells(args.cells)
    inventory_map = build_sample_inventory(catalog)
    station = inventory_map.get(args.station)
    if station is None:
        print(f"Unknown station: {args.station}. Available: {', '.join(inventory_map)}", file=sys.stderr)
        return 1

    drivers = _load_drivers(args.drivers) if args.drivers else _sample_drivers()
    driver = next((d for d in drivers if d.name == args.driver), None)
    if driver is None:
        print(f"Unknown driver: {args.driver}. Available: {', '.join(d.name for d in drivers)}", file=sys.stderr)
        return 1

    matcher = BatteryMatcher(catalog)
    alternates = [inventory_map[s] for s in inventory_map if s != args.station]

    result = decide_swap(
        driver,
        station,
        matcher,
        min_soh=args.min_soh,
        min_soc=args.min_soc,
        warning_margin=args.warning_margin,
        alternate_stations=alternates,
        charge_power_kw=args.charge_power_kw,
    )

    print("=" * 70)
    print(f" Swap decision — {driver.name} at {station.station_id} ({station.station_name})")
    print("=" * 70)
    print(f" Decision:  {result.decision.value.upper()}")
    print(f" Reason:    {result.reason}")
    print(f" Trip need: {result.trip_need_km:.0f} km  |  projected: {result.projected_range_km:.0f} km  |  margin: {result.margin_km:+.0f} km")
    if result.selected_pack:
        p = result.selected_pack
        print(f" Selected:  {p.serial} — {p.cell.chemistry} — SoH {p.soh:.0%} — SoC {p.soc:.0%} — "
              f"{p.cycle_count} cycles")
    if result.charge_time_min is not None:
        print(f" Charge:    ≈{result.charge_time_min:.0f} min at {args.charge_power_kw} kW")
    if result.alternate_stations:
        print(f" Alternate stations: {', '.join(result.alternate_stations)}")
    print(f" Score:     {result.score:.3f}")
    print(f" Subscores: range {result.subscores.get('range', 0):.2f}  cost {result.subscores.get('cost', 0):.2f}  "
          f"longevity {result.subscores.get('longevity', 0):.2f}  performance {result.subscores.get('performance', 0):.2f}  "
          f"weight {result.subscores.get('weight', 0):.2f}  climate {result.subscores.get('climate', 0):.2f}  "
          f"charging {result.subscores.get('charging', 0):.2f}")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result.to_dict(), fh, indent=2)
        print(f"\nWrote {args.out}")

    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo":
        return cmd_demo(args)
    if args.command == "match":
        return cmd_match(args)
    if args.command == "bms":
        return cmd_bms(args)
    if args.command == "tco":
        return cmd_tco(args)
    if args.command == "swap":
        return cmd_swap(args)
    parser.print_help()
    return 1