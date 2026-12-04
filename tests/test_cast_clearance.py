import unittest

from raid_analysis.reporting.cast_clearance import cast_clearance, cone_clearance, nearest_clearance
from raid_analysis.reporting.contact_replay import ReplayFrame
from raid_analysis.reporting.map_geometry import Circle, MapGeometry


class NearestClearanceTests(unittest.TestCase):
    def test_cone_projection_uses_all_edges_and_rejects_an_ambiguous_side(self):
        # A 45-degree edge is the diagonal y = -x. The perpendicular
        # from (4, -8) meets it at (6, -6).
        self.assertEqual(cone_clearance((4, -8), (0, 0), [(0, 45)], (1,)).point, (6, -6))
        # Another sector covers that projection. The closest shared gap
        # starts due east, so the projection now lies on the x axis.
        together = cone_clearance((4, -8), (0, 0), [(0, 45), (65, 25)], (1, 2))
        self.assertEqual((together.point, together.events), ((4, 0), (1, 2)))
        self.assertIsNone(cone_clearance((0, -8), (0, 0), [(0, 45)], (1,)).point)
        self.assertIsNone(cone_clearance((0, 0), (0, 0), [(0, 45)], (1,)).point)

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

    def test_ring_admits_both_safe_regions_subject_to_other_casts_and_a_unique_minimum(self):
        ring = [(Circle(0, 0, 4), Circle(0, 0, 12))]
        self.assertEqual(nearest_clearance((6, 0), [], [], missed_rings=ring).point, (4, 0))
        self.assertEqual(nearest_clearance((10, 0), [], [], missed_rings=ring).point, (12, 0))
        self.assertIsNone(nearest_clearance((8, 0), [], [], missed_rings=ring).point)
        self.assertEqual(nearest_clearance((6, 0), [Circle(0, 0, 5)], [], missed_rings=ring).point, (12, 0))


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


class MovementSegmentTests(unittest.TestCase):
    def setUp(self):
        bounds = {"lower": 4, "upper": 10, "status": "limited", "miss_pulls": 3, "surrounding_misses": True,
                  "holdout_decisive_misses": 6, "holdout_errors": 0}
        self.footprint = {"display_basis": "exact", "status": "contradicted", "observed_reach": 9,
                          "nearest_miss": 8, "stationary": bounds}
        self.cast = {"event": 1, "position": [0, 0], "hit_players": 0, "hits": [], "footprint": self.footprint}
        self.before = {"player": 1, "event": 8, "time_ms": 97, "position": [2, 6]}
        self.after = {"player": 1, "event": 12, "time_ms": 109, "position": [14, 6]}
        self.frame = {"casts": [self.cast], "time_ms": 100, "radius": 134, "removals": [],
                      "players": [self.before], "next_positions": [self.after]}
        self.finding = {"anchor": self.cast, "onset_ms": 90, "carriers": [], "map_frames": [self.frame]}

    def placement(self, *, carrier=None):
        geometry = MapGeometry(self.finding)
        if carrier:
            geometry.replay[100] = ReplayFrame(12, {})
        estimate = geometry.replay_position(100, 1)
        assert estimate is not None
        return cast_clearance(geometry, self.frame, 1, geometry.point(estimate), replay=True, carrier=carrier)

    def test_confirmed_miss_constrains_the_interpolated_dot_along_the_recorded_direction(self):
        # A quarter of the way along the segment is (5,6). A radius-10
        # circle meets y=6 at x=8. The next sample is in that safe direction.
        result = self.placement()
        assert result is not None
        self.assertEqual((result.point, result.sample_events, result.events), ((168, 166), (8, 12), (1,)))
        self.assertEqual(self.footprint["status"], "contradicted")
        # Reverse the sample order. The earlier sample now supports the same point.
        self.before.update(position=[14, 6], time_ms=91)
        self.after.update(position=[2, 6], time_ms=103)
        self.assertEqual(self.placement(), result)

    def test_whole_wave_and_active_front_constrain_the_same_point(self):
        second = {**self.cast, "event": 2, "position": [2, 0]}
        self.frame["casts"].append(second)
        result = self.placement()
        assert result is not None
        self.assertEqual((result.point, result.events), ((170, 166), (1, 2)))
        active = {"player": 1, "removal_ms": 110, "removal_event": 41}
        constrained = self.placement(carrier=active)
        assert constrained is not None
        # The ring at x=0 has radius 12. At y=6 its edge lies at sqrt(108).
        self.assertAlmostEqual((constrained.point or (0, 0))[0], 170.4, delta=.03)
        self.frame["removals"] = [41]
        self.assertIsNone(getattr(self.placement(carrier=active), "point", None))
        self.frame["removals"] = []
        for changes in ({"hit_players": None}, {"hit_players": 1, "hits": [{"player": 1, "event": 53, "amount": 4}]},
                        {"footprint": {}}, {"position": [13, 6]}):
            with self.subTest(changes=changes):
                self.frame["casts"][-1] = {**second, **changes}
                self.assertIsNone(getattr(self.placement(), "point", None))

    def test_ambiguous_directions_unsupported_radius_and_missing_samples_abstain(self):
        self.before.update(position=[-14, 0], time_ms=91)
        self.after.update(position=[14, 0], time_ms=109)
        result = self.placement()
        assert result is not None
        self.assertIsNone(result.point)
        self.assertIn("directions", result.reason or "")
        self.before.update(position=[2, 6], time_ms=97)
        self.footprint["stationary"]["holdout_errors"] = 1
        self.assertIsNone(getattr(self.placement(), "point", None))
        self.footprint["stationary"]["holdout_errors"] = 0
        self.frame["next_positions"] = []
        geo = MapGeometry(self.finding)
        self.assertIsNone(getattr(cast_clearance(geo, self.frame, 1, (162, 166), replay=True), "point", None))

    def test_direct_miss_bound_can_support_a_segment_but_never_supersedes_a_packet_position(self):
        self.footprint.update(status="bounded", nearest_miss=10)
        del self.footprint["stationary"]
        result = self.placement()
        assert result is not None
        self.assertEqual(result.point, (168, 166))
        self.frame["damage_receipts"] = [{"player": 1, "time_ms": 100, "event": 21, "position": [3, 5]}]
        self.assertIsNone(getattr(self.placement(), "point", None))
