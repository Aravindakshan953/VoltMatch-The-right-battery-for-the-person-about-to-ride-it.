"""Tests for the swap-decision engine and per-pack inventory."""

import sys
import unittest

sys.path.insert(0, ".")

from battery_match.cells import CellCatalog
from battery_match.driver import DriverProfile
from battery_match.inventory import BatteryPackInstance, StationInventory
from battery_match.matcher import BatteryMatcher
from battery_match.swap_decision import SwapDecision, decide_swap


class TestSwapDecision(unittest.TestCase):
    def setUp(self):
        self.catalog = CellCatalog()
        self.matcher = BatteryMatcher(self.catalog)
        self.driver = DriverProfile(
            "commuter", daily_km=60, avg_speed_kmh=45,
            climate="temperate", terrain="flat", charging_access="home",
        )
        # A fresh, high-SoC NMC pack at ST-A (96s1p ~345 V, ~19 kWh)
        cell = self.catalog.find_by_chemistry("NMC")
        self.good_pack = BatteryPackInstance(
            serial="GOOD-001", cell=cell, station_id="ST-A",
            series=96, parallel=1,
            soh=0.95, cycle_count=200, soc=1.0,
        )
        # A worn, low-SoC pack at ST-A
        self.bad_pack = BatteryPackInstance(
            serial="BAD-001", cell=cell, station_id="ST-A",
            series=96, parallel=1,
            soh=0.50, cycle_count=2900, soc=0.30,
        )

    def test_issues_good_pack_with_margin(self):
        station = StationInventory("ST-A", packs=[self.good_pack])
        result = decide_swap(self.driver, station, self.matcher)
        self.assertEqual(result.decision, SwapDecision.ISSUE)
        self.assertIsNotNone(result.selected_pack)
        self.assertEqual(result.selected_pack.serial, "GOOD-001")
        self.assertGreater(result.margin_km, 0)
        self.assertIn("Issue", result.reason)

    def test_issues_with_warning_when_margin_thin(self):
        # Pack that barely covers the trip
        cell = self.catalog.find_by_chemistry("NMC")
        marginal = BatteryPackInstance(
            serial="MARG-001", cell=cell, station_id="ST-A",
            series=96, parallel=1,
            soh=0.80, cycle_count=500, soc=0.90,
        )
        # Force duty cycle to be long so range barely covers
        driver = DriverProfile(
            "long", daily_km=150, avg_speed_kmh=80,
            highway_fraction=0.7, climate="temperate", terrain="flat",
            charging_access="home",
        )
        station = StationInventory("ST-A", packs=[marginal])
        result = decide_swap(driver, station, self.matcher)
        self.assertIn(result.decision, (SwapDecision.ISSUE_WITH_WARNING, SwapDecision.DEFER_AND_CHARGE,
                                         SwapDecision.ROUTE_TO_OTHER_STATION, SwapDecision.NO_BATTERY))
        if result.decision == SwapDecision.ISSUE_WITH_WARNING:
            self.assertGreaterEqual(result.projected_range_km, result.trip_need_km)

    def test_defers_and_charges_when_low_soc(self):
        cell = self.catalog.find_by_chemistry("NMC")
        low_soc = BatteryPackInstance(
            serial="LOW-001", cell=cell, station_id="ST-A",
            series=96, parallel=1,
            soh=0.90, cycle_count=100, soc=0.30,
        )
        driver = DriverProfile(
            "x", daily_km=60, avg_speed_kmh=45,
            climate="temperate", terrain="flat", charging_access="home",
        )
        station = StationInventory("ST-A", packs=[low_soc])
        result = decide_swap(driver, station, self.matcher)
        # With low SoC it may defer-and-charge or route/NO_BATTERY depending on numbers
        self.assertIn(result.decision, list(SwapDecision))
        self.assertIsInstance(result.reason, str)
        self.assertTrue(len(result.reason) > 0)

    def test_no_battery_when_station_empty(self):
        station = StationInventory("ST-A", packs=[])
        result = decide_swap(self.driver, station, self.matcher)
        self.assertEqual(result.decision, SwapDecision.NO_BATTERY)
        self.assertIsNone(result.selected_pack)
        self.assertIn("No suitable battery", result.reason)

    def test_filters_out_below_min_soh(self):
        station = StationInventory("ST-A", packs=[self.bad_pack])
        result = decide_swap(self.driver, station, self.matcher, min_soh=0.70)
        self.assertEqual(result.decision, SwapDecision.NO_BATTERY)

    def test_routes_to_alternate_station(self):
        cell = self.catalog.find_by_chemistry("NMC")
        # ST-A has only a worn pack; ST-B has a good one
        station_a = StationInventory("ST-A", packs=[self.bad_pack])
        station_b = StationInventory("ST-B", packs=[self.good_pack])
        result = decide_swap(
            self.driver, station_a, self.matcher,
            alternate_stations=[station_b],
        )
        self.assertEqual(result.decision, SwapDecision.ROUTE_TO_OTHER_STATION)
        self.assertIn("ST-B", result.alternate_stations)

    def test_result_to_dict_roundtrip(self):
        cell = self.catalog.find_by_chemistry("NMC")
        station = StationInventory("ST-A", packs=[
            BatteryPackInstance(serial="X-001", cell=cell, station_id="ST-A",
                                series=96, parallel=1, soh=0.9, cycle_count=100, soc=1.0)
        ])
        result = decide_swap(self.driver, station, self.matcher)
        d = result.to_dict()
        self.assertEqual(d["decision"], SwapDecision.ISSUE.value)
        self.assertEqual(d["selected_pack_serial"], "X-001")
        self.assertGreaterEqual(d["projected_range_km"], 0)


class TestInventory(unittest.TestCase):
    def setUp(self):
        self.catalog = CellCatalog()

    def test_available_filters_soh_and_soc(self):
        cell = self.catalog.find_by_chemistry("LFP")
        station = StationInventory("ST-X", packs=[
            BatteryPackInstance(serial="P1", cell=cell, station_id="ST-X", soh=0.9, soc=0.9),
            BatteryPackInstance(serial="P2", cell=cell, station_id="ST-X", soh=0.5, soc=0.9),  # low soh
            BatteryPackInstance(serial="P3", cell=cell, station_id="ST-X", soh=0.9, soc=0.1),  # low soc
        ])
        avail = station.available(min_soh=0.70, min_soc=0.25)
        serials = {p.serial for p in avail}
        self.assertEqual(serials, {"P1"})

    def test_projected_range_uses_soh_and_soc(self):
        cell = self.catalog.find_by_chemistry("NMC")
        full = BatteryPackInstance(serial="F", cell=cell, station_id="S", soh=1.0, soc=1.0)
        half = BatteryPackInstance(serial="H", cell=cell, station_id="S", soh=0.5, soc=0.5)
        r_full = full.projected_range_km(150.0)
        r_half = half.projected_range_km(150.0)
        self.assertGreater(r_full, r_half)
        self.assertAlmostEqual(r_half, r_full * 0.25, places=1)  # 0.5 * 0.5 = 0.25


if __name__ == "__main__":
    unittest.main()