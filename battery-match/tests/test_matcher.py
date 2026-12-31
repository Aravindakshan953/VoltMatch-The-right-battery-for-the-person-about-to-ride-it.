"""Unit tests for the matching engine."""

import unittest
import sys

sys.path.insert(0, ".")

from battery_match.cells import CellCatalog
from battery_match.driver import DriverProfile
from battery_match.matcher import BatteryMatcher


class TestMatcher(unittest.TestCase):
    def setUp(self):
        self.matcher = BatteryMatcher()

    def test_returns_ranked_recommendations(self):
        driver = DriverProfile(
            "commuter", daily_km=50, avg_speed_kmh=45,
            climate="temperate", terrain="flat", charging_access="home",
        )
        recs = self.matcher.match(driver, top_n=5)
        self.assertTrue(recs, "expected at least one feasible recommendation")
        self.assertEqual(
            [r.rank for r in recs], list(range(1, len(recs) + 1))
        )
        scores = [r.breakdown.total for r in recs]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_hard_range_filter_respected(self):
        driver = DriverProfile(
            "long", daily_km=200, avg_speed_kmh=90, highway_fraction=0.8,
            climate="hot", min_range_km=300, priority="range",
        )
        recs = self.matcher.match(driver, top_n=5)
        for r in recs:
            self.assertGreaterEqual(
                r.est_range_km, 285, f"{r.pack.name}: {r.est_range_km:.0f} km < 300 km"
            )

    def test_scoring_fields_in_range(self):
        driver = DriverProfile("x", daily_km=60, avg_speed_kmh=40)
        recs = self.matcher.match(driver)
        for r in recs:
            b = r.breakdown
            for attr in ("range_score", "cost_score", "longevity_score",
                         "performance_score", "weight_score", "climate_score",
                         "charging_score", "total"):
                value = getattr(b, attr)
                self.assertGreaterEqual(value, 0.0)
                self.assertLessEqual(value, 1.0)


if __name__ == "__main__":
    unittest.main()