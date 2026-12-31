"""Unit tests for the digital BMS simulator."""

import unittest
import sys

sys.path.insert(0, ".")

from battery_match.cells import CellCatalog
from battery_match.bms import PackSim, AdcSpec, BalancingSpec


class TestBms(unittest.TestCase):
    def setUp(self):
        catalog = CellCatalog()
        cell = catalog.find_by_chemistry("NMC")
        self.pack = catalog.build_pack(cell, 96, 2)

    def test_soc_stays_bounded_under_discharge(self):
        sim = PackSim(self.pack)
        profile = [(3600.0, 100.0)]  # 1 h @ 100 A
        sim.run(profile)
        s = sim.summary()
        self.assertGreaterEqual(s["soc_min"], 0.0)
        self.assertLessEqual(s["soc_max"], 1.0)
        self.assertLess(s["spread_final"], 0.25)

    def test_charge_then_drift_correction(self):
        sim = PackSim(self.pack)
        # Charge at C/10, then rest: OCV correction should keep SoC sane
        sim.run([(3600.0, -11.0), (3600.0, 0.0)])
        s = sim.summary()
        self.assertGreaterEqual(s["soc_min"], 0.0)
        self.assertLessEqual(s["soc_max"], 1.0)

    def test_balancing_events_logged_for_spread(self):
        catalog = CellCatalog()
        cell = catalog.find_by_chemistry("LFP")
        pack = catalog.build_pack(cell, 24, 1)
        sim = PackSim(
            pack,
            balancing=BalancingSpec(threshold_soc=0.01, check_every_s=1.0),
        )
        # imbalance the cells manually to force balancing
        sim.states[0].soc = 0.95
        sim.states[1].soc = 0.55
        sim.run([(10.0, 5.0)])
        self.assertGreater(sim.summary()["balancing_events"], 0)


if __name__ == "__main__":
    unittest.main()