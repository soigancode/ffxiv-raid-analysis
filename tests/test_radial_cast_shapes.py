import unittest

from raid_analysis.mechanics.cast_positions import CastPosition
from raid_analysis.mechanics.radial_cast_shapes import radial_pairs, radial_samples, radial_shapes


def pair():
    common = {"time_ms": 1000, "source": 18, "hits": [], "hit_players": 0}
    return [{**common, "event": 1, "instance": 5, "ability": 10, "position": [60, 10]},
            {**common, "event": 2, "instance": 6, "ability": 20, "position": [10, 10]}]


def pull(fight, hits, misses, ability=10):
    points = [(p, True) for p in hits] + [(p, False) for p in misses]
    samples = [{"source": 18, "ability": ability, "companion": 20 if ability == 10 else 10,
                "offset": offset, "events": [n], "hit": hit} for n, (offset, hit) in enumerate(points, 1)]
    return {"report_code": "example", "fight_id": fight, "start_epoch_ms": fight, "radial_samples": samples}


class RadialCastShapeTests(unittest.TestCase):
    def test_distinct_origins_and_companion_keep_cast_families_separate(self):
        first, second = pair()
        for change in ({"position": first["position"]}, {"instance": None}, {"instance": first["instance"]},
                       {"ability": first["ability"]}, {"source": 19}, {"time_ms": 1001}):
            with self.subTest(change=change):
                self.assertEqual(radial_pairs([first, {**second, **change}]), [])
        self.assertEqual(radial_pairs([first, second, {**first, "event": 3}]), [])
        closed = [pull(1, [(3, 4)], [(6, 8), (0, -12)]), pull(2, [], [(-12, 0), (12, 0)])]
        self.assertIn(1, radial_shapes([first, second], closed))
        self.assertEqual(radial_shapes([first, {**second, "ability": 21}], closed), {})

    def test_uses_cast_time_position_and_keeps_uncertain_or_dead_nonrecipients_out(self):
        first, second = pair()
        first.update(hits=[[1, 15], [2, 16]], hit_players=2, hit_amounts={"15": 14, "16": 0},
                     hit_coordinates={"15": {"position": [99, 99]}})
        positions = [CastPosition(1, (63, 14), [4], [], False, False),
                     CastPosition(2, (62, 10), [5], [], True, False),
                     CastPosition(3, (62, 12), [6], [], False, False),
                     CastPosition(4, (60, 20), [], [7, 9], False, True)]
        pos = {1: positions}
        samples = radial_samples([first, second], pos)
        self.assertEqual([(s["hit"], s["offset"], s["events"]) for s in samples],
                         [(True, [3, 4], [1, 2, 4, 15]), (False, [0, 10], [1, 2, 7, 9])])
        first["hit_players"] = None
        self.assertEqual(radial_samples([first, second], pos), samples[:1])

    def test_reports_inner_and_outer_witness_bounds_in_log_units(self):
        witnesses = [pull(1, [(3, 4)], [(0, 2), (6, 8), (0, -12)]),
                     pull(2, [(0, 6)], [(-2, 0), (-12, 0), (12, 0)])]
        # Both abilities have outer misses. Only one also has independently measured inner misses.
        for witness in witnesses:
            witness["radial_samples"].extend({**s, "ability": 20, "companion": 10}
                                             for s in list(witness["radial_samples"])
                                             if max(map(abs, s["offset"])) > 2)
        shapes = radial_shapes(pair(), witnesses)
        ring, disk = shapes[1], shapes[2]
        self.assertEqual((ring["kind"], ring["inner_bounds"], ring["inner_radius"]), ("donut", [2, 5], 3.5))
        self.assertEqual((disk["kind"], disk["outer_bounds"], disk["radius"]), ("circle", [6, 10], 8))
        self.assertEqual((ring["outer_bounds"], ring["radius"], ring["hit_pulls"]), ([6, 10], 8, 2))
        self.assertEqual(set(ring["evidence"]), {"example/fight 1/event 1", "example/fight 1/event 2",
                                                "example/fight 1/event 3", "example/fight 2/event 1"})

    def test_contradicted_band_is_flagged_and_one_sided_controls_leave_the_shape_unresolved(self):
        controls = [pull(1, [(3, 4)], [(6, 8), (0, -12)]), pull(2, [(0, 7)], [(-12, 0)])]
        self.assertIn(1, radial_shapes(pair(), controls))
        for radius in (5, 6, 7):
            with self.subTest(radius=radius):
                shape = radial_shapes(pair(), [*controls, pull(3, [], [(radius, 0)])])[1]
                self.assertEqual((shape["status"], shape["conflict_count"], shape["outer_bounds"]),
                                 ("conflict", 1, [7, 10]))
        self.assertEqual(radial_shapes(pair(), controls[:1]), {})
        self.assertEqual(radial_shapes(pair(), [*controls, pull(3, [], [(1, 0)]), pull(4, [], [(2, 0)])]), {})
        self.assertEqual(radial_shapes(pair(), [*controls, pull(3, [], [(0, 0)]),
                                                pull(4, [], [(0, 0)])])[1]["inner_bounds"], [0, 5])
