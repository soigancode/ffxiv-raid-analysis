import unittest

from raid_analysis.reporting.cast_clearance import cast_clearance, nearest_clearance
from raid_analysis.reporting.map_geometry import Circle, MapGeometry


class NearestClearanceTests(unittest.TestCase):
    def test_one_rim(self):
        rim = Circle(0, 0, 10)
        self.assertEqual(nearest_clearance((3, 4), [rim], []).point, (6, 8))
        self.assertEqual(nearest_clearance((6, 8), [rim], []).point, (6, 8))

    def test_overlap_with_two_possible_intersections(self):
        # These rims intersect at (0, 4) and (0, -4). Each individual radial
        # projection from (0, 1) would still lie inside the other disk.
        rims = [Circle(-3, 0, 5), Circle(3, 0, 5)]
        for order in [rims, rims[::-1]]:
            self.assertEqual(nearest_clearance((0, 1), order, []).point, (0, 4))
            self.assertIsNone(nearest_clearance((0, 0), order, []).point)

    def test_miss_and_positive_must_both_fit(self):
        rim, core = Circle(-3, 0, 5), Circle(3, 0, 5)
        self.assertEqual(nearest_clearance((-4, 1), [rim], [core]).point, (0, 4))
        impossible = nearest_clearance((0, 1), [Circle(0, 0, 5)], [Circle(1, 0, 1)])
        self.assertIsNone(impossible.point)
        self.assertIn("no common position", impossible.reason or "")

    def test_at_the_centre_only_an_isolated_feasible_direction_is_unique(self):
        rim = Circle(0, 0, 5)
        for hits in [[], [Circle(3, 0, 4)], [Circle(0, 0, 5)]]:
            result = nearest_clearance((0, 0), [rim], hits)
            self.assertIsNone(result.point)
            self.assertIn("directions", result.reason or "")
        self.assertEqual(nearest_clearance((0, 0), [rim], [Circle(4, 0, 1)]).point, (5, 0))
        # A diagonal internal tangency is also a single direction at the map's precision.
        self.assertEqual(nearest_clearance((0, 0), [Circle(0, 0, 2.4)], [Circle(.9, 1.2, .9)]).point,
                         (1.44, 1.92))

    def test_published_hundredths_still_clear_the_rim(self):
        # Ordinary rounding gives (2.24, 4.47), whose squared distance is
        # 24.9985. Of the adjacent feasible hundredths, (2.24, 4.48) is nearest
        # the continuous projection (sqrt(5), 2*sqrt(5)).
        self.assertEqual(nearest_clearance((1, 2), [Circle(0, 0, 5)], []).point, (2.24, 4.48))


class FrameClearanceTests(unittest.TestCase):
    def setUp(self):
        self.cast = {"event": 1, "position": [0, 0], "hit_players": 0, "hits": [],
                     "footprint": {"display_basis": "stationary_candidate",
                                   "stationary": {"lower": 6, "upper": 10, "status": "limited"}}}
        self.sample = {"player": 1, "time_ms": 99, "position": [3, 4]}
        self.frame = {"casts": [self.cast], "time_ms": 100, "radius": 134, "removals": [],
                      "players": [self.sample]}
        self.finding = {"anchor": self.cast, "onset_ms": 98, "carriers": [], "map_frames": [self.frame]}

    def placement(self, replay):
        geometry = MapGeometry(self.finding)
        return cast_clearance(geometry, self.frame, 1, (163, 164), replay=replay)

    def test_held_only_sample_and_view_specific_conflict(self):
        for replay in (True, False):
            example = self.placement(replay)
            assert example is not None
            self.assertEqual((example.point, example.events), ((166, 168), (1,)))
        # The interpolated centre is now outside; the held observation remains inside.
        self.frame["next_positions"] = [{"player": 1, "time_ms": 101, "position": [27, 4]}]
        self.assertIsNone(self.placement(True))
        self.assertIsNotNone(self.placement(False))
        self.sample["time_ms"] = 100
        self.assertIsNone(self.placement(False))

    def test_unknown_companion_prevents_a_combined_illustration(self):
        second = {**self.cast, "event": 2, "hit_players": None}
        self.frame["casts"].append(second)
        result = self.placement(True)
        assert result is not None
        self.assertIsNone(result.point)
        self.assertEqual(result.events, (1, 2))
        second.update(hit_players=0)
        del second["footprint"]
        result = self.placement(True)
        assert result is not None
        self.assertIsNone(result.point)

    def test_hit_alone_never_relocates_a_player(self):
        self.cast.update(hit_players=1, hits=[{"player": 1, "amount": 10}])
        self.sample["position"] = [15, 20]
        self.assertIsNone(self.placement(True))
