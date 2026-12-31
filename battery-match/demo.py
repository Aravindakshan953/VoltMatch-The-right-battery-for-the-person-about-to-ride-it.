from battery_match.cells import CellCatalog
from battery_match.driver import DriverProfile, estimate_duty_cycle
from battery_match.matcher import BatteryMatcher
from battery_match.bms import PackSim, BalancingSpec
from battery_match.tco import compute_tco
from battery_match.inventory import build_sample_inventory
from battery_match.swap_decision import decide_swap

DRIVERS = [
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

SWAP_CASES = [
    ("Urban Commuter", "ST-A"),
    ("Highway Road Warrior", "ST-A"),
    ("Hilly Cold-Climate Driver", "ST-C"),
]


def rule(char: str = "=") -> str:
    return char * 72


def show_matches(matcher: BatteryMatcher) -> None:
    for driver in DRIVERS:
        duty = estimate_duty_cycle(driver)
        recs = matcher.match(driver, top_n=3)

        print(f"\n{driver.name} — {driver.daily_km:.0f} km/day, "
              f"{driver.avg_speed_kmh:.0f} km/h, {driver.climate}, {driver.terrain}, "
              f"charging: {driver.charging_access}")
        print(f"  Duty cycle: {duty.wh_per_km:.0f} Wh/km → "
              f"{duty.daily_energy_wh:.0f} Wh/day → pack needs "
              f"{duty.required_pack_energy_wh:.0f} Wh")

        if not recs:
            print("  No feasible pack found.")
            continue

        for r in recs:
            print(f"{r.pack.series}s{r.pack.parallel}p — score {r.breakdown.total:.2f} — "
                  f"≈{r.est_range_km:.0f} km range — pack ≈${r.est_pack_cost_usd:,.0f} — "
                  f"TCO ≈${r.est_tco_usd:,.0f} — ${r.cost_per_km_usd:.2f}/km")
            print(f"      {'; '.join(r.breakdown.reasons[:2])}")


def run_bms_check(matcher: BatteryMatcher, driver: DriverProfile) -> tuple:
    duty = estimate_duty_cycle(driver)
    pack = matcher.match(driver, top_n=1)[0].pack

    current_a = duty.avg_power_w / pack.nominal_voltage_v
    sim = PackSim(pack, ambient_c=35.0, balancing=BalancingSpec(mode="passive"))
    sim.run([(3600.0, current_a)] * 2)
    s = sim.summary()

    print(f"\n--- BMS validation: {driver.name} on {pack.cell.chemistry} "
          f"{pack.series}s{pack.parallel}p — 2 h @ {current_a:.1f} A, 35 °C ---")
    print(f"  SoC window: {s['soc_min']:.2f} - {s['soc_max']:.2f} "
          f"(spread {s['spread_final']:.2%})")
    print(f"  Max cell temperature: {s['temp_max_c']:.1f} °C")
    print(f"  Balancing events: {s['balancing_events']}  "
          f"Energy out: {s['energy_out_wh']:.0f} Wh")

    return pack, duty


def show_tco(pack, duty, driver: DriverProfile) -> None:
    tco = compute_tco(
        pack, duty, driver.years_ownership, 15000.0, 0.15,
        cycle_life_years=pack.cell.cycle_life_at_80_dod / 365.0,
        calendar_life_years=pack.cell.calendar_life_years,
    )
    print(f"\n--- TCO: {pack.name} over {driver.years_ownership} yrs ---")
    print(f"  Pack cost: ${tco.pack_cost_usd:,.0f} | life {tco.life_years:.1f} yrs | "
          f"replacements: {tco.replacements} | energy: ${tco.energy_cost_usd:,.0f}")
    print(f"  Total: ${tco.total_usd:,.0f}  ({tco.cost_per_km:.3f} USD/km)")


def run_swaps(catalog: CellCatalog, matcher: BatteryMatcher) -> None:
    print("\n" + rule())
    print(" Swap decisions — which battery to issue at each station (fallback included)")
    print(rule())

    inventory = build_sample_inventory(catalog)

    for name, station_id in SWAP_CASES:
        driver = next(d for d in DRIVERS if d.name == name)
        station = inventory[station_id]
        alternates = [inventory[s] for s in inventory if s != station_id]

        result = decide_swap(
            driver, station, matcher,
            min_soh=0.70, min_soc=0.25,
            alternate_stations=alternates,
        )

        print(f"\n  {name} @ {station_id} ({station.station_name})")
        print(f"    Decision: {result.decision.value.upper()}")
        print(f"    {result.reason}")
        if result.selected_pack:
            p = result.selected_pack
            print(f"    Pack: {p.serial} — SoH {p.soh:.0%} — SoC {p.soc:.0%} — "
                  f"{result.projected_range_km:.0f} km projected vs "
                  f"{result.trip_need_km:.0f} km needed")
        if result.charge_time_min is not None:
            print(f"    Charge: {result.charge_time_min:.0f} min before issue")
        if result.alternate_stations:
            print(f"    Alternate stations: {', '.join(result.alternate_stations)}")


def main() -> None:
    catalog = CellCatalog()
    matcher = BatteryMatcher(catalog)

    print(rule())
    print(" VoltMatch — right battery for the right driver (Hacksmart 2.0 demo)")
    print(rule())

    show_matches(matcher)

    road_warrior = DRIVERS[1]
    pack, duty = run_bms_check(matcher, road_warrior)
    show_tco(pack, duty, road_warrior)

    run_swaps(catalog, matcher)

    print("\nDemo complete — try `python3 -m battery_match swap --station ST-A "
          "--driver 'Highway Road Warrior'`")


if __name__ == "__main__":
    main()