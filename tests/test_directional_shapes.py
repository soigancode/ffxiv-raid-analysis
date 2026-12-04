import unittest
from math import cos, degrees, radians, sin

from raid_analysis.mechanics.cast_positions import CastPosition
from raid_analysis.mechanics.directional_shapes import directional_samples, directional_shapes, directional_waves


def volley(at=1000, first=20):
    # Four independent emitters face approximately east, south, west and north.
    return [{"source": 90, "ability": 41, "time_ms": at + delay, "event": first + i, "packet": first + i,
             "instance": i + 1, "facing": facing, "position": [100, 200], "hit_players": 0, "hits": []}
            for i, (facing, delay) in enumerate(((0, 0), (157, 38), (314, 38), (471, 72)))]


def pull(fight, cast, angle, reach):
    world = cast["facing"] / 100 + radians(angle)
    point = [100 + cos(world) * reach, 200 + sin(world) * reach]
    number = cast["event"]
    hit = number + 100
    cast.update(hits=[[1, hit]], hit_players=1, hit_amounts={str(hit): 120},
                hit_coordinates={str(hit): {"position": [900, 900], "calculated": {
                    "position": point, "event": number + 50, "time_ms": cast["time_ms"]}}})
    return {"start_epoch_ms": fight, "fight_id": fight, "report_code": "Example"}


class DirectionalShapesTests(unittest.TestCase):
    def test_wave_preserves_source_times_and_separates_repeated_firings(self):
        waves = directional_waves(list(reversed(volley() + volley(1230, 80))))
        self.assertEqual([[20, 21, 22, 23], [80, 81, 82, 83]], [[c["event"] for c in w] for w in waves])
        self.assertEqual([1000, 1038, 1038, 1072], [c["time_ms"] for c in waves[0]])

    def test_duplicate_packets_or_instances_do_not_prove_distinct_directions(self):
        for field in ("instance", "packet", "facing"):
            with self.subTest(field=field):
                casts = volley()
                casts[-1][field] = casts[0][field]
                self.assertEqual([], directional_waves(casts))
        casts = volley()
        for cast in casts:
            cast["time_ms"] += (cast["instance"] - 1) * 90
        self.assertEqual([], directional_waves(casts))

    def test_incomplete_or_separate_origins_do_not_yield_a_partial_volley(self):
        casts = volley()
        extra = {**casts[0], "instance": 5, "packet": 1212, "event": 912}
        for field, value in (("position", [150, 100]), ("position", None), ("facing", None)):
            with self.subTest(field=field, value=value):
                self.assertEqual([], directional_waves([*casts, {**extra, field: value}]))

    def _single_grid(self, fight, first, *, misses=True):
        casts = volley(first=first)
        peer = pull(fight, casts[fight % 2], -10, 50)
        pull(fight, casts[2 + fight % 2], 12, 85)
        # Exact safe bearings at -16° and +18° bound the damaging arc. Neither
        # of the live witnesses stands beyond the furthest recorded hit.
        readings = []
        if misses:
            for n, angle in enumerate((-16, 18)):
                point = (100 + 72 * cos(radians(angle)), 200 + 72 * sin(radians(angle)))
                readings.append(CastPosition(7 + n, point, [901 + n], [], True, False))
        peer["directional_samples"] = directional_samples(casts, {first: readings})
        return casts, peer

    def test_width_is_bounded_by_hits_and_negatives_and_transfers_to_another_pull(self):
        casts, p1 = self._single_grid(1, 20)
        _, p2 = self._single_grid(2, 120)
        shapes = directional_shapes(casts, [p1, p2])
        self.assertEqual(set(range(20, 24)), set(shapes))
        shape = shapes[20]
        self.assertEqual("cone", shape["kind"])
        self.assertAlmostEqual(14, shape["half_angle_deg"])
        self.assertEqual("recorded", shape["axis_model"])
        self.assertAlmostEqual(12, shape["half_angle_bounds_deg"][0])
        self.assertAlmostEqual(16, shape["half_angle_bounds_deg"][1])
        self.assertAlmostEqual(90, shape["heading_deg"])
        self.assertEqual(90, shape["facing_deg"])
        self.assertAlmostEqual(85, shape["observed_reach"])
        self.assertIsNone(shape["radius"])
        self.assertEqual(4, shape["hit_count"])
        self.assertAlmostEqual((90 + degrees(4.71)) % 360, shapes[23]["heading_deg"])
        self.assertTrue(any(ref.endswith("/event 901") for ref in shape["evidence"]))
        self.assertEqual("direction", directional_shapes(casts, [p1])[20]["kind"])
        for p in (p1, p2):
            p["directional_samples"] = [s for s in p["directional_samples"] if s["hit"]]
        self.assertEqual("direction", directional_shapes(casts, [p1, p2])[20]["kind"])

    def test_failed_sector_keeps_caster_direction_and_counterexample_not_distant_miss(self):
        casts, p1 = self._single_grid(1, 20)
        _, p2 = self._single_grid(2, 120)
        near = CastPosition(7, (132, 200), [], [801, 802], False, True)
        far = CastPosition(8, (220, 200), [909], [], True, False)
        p1["directional_samples"].extend(s for s in directional_samples(casts, {20: [near, far]}) if not s["hit"])
        inferred = directional_shapes(casts, [p1, p2])[20]
        self.assertEqual(("direction", "conflict", 1), (inferred["kind"], inferred["status"], inferred["conflict_count"]))
        self.assertIn("Example/fight 1/event 802", inferred["evidence"])
        self.assertNotIn("Example/fight 1/event 909", inferred["evidence"])
        self.assertNotIn("half_angle_deg", inferred)

    def test_one_pull_cannot_choose_edges_that_fail_on_the_other(self):
        casts, p1 = self._single_grid(1, 20)
        _, p2 = self._single_grid(2, 120)
        # Both datasets admit an edge between 15 and 16°. The midpoint learned
        # on just the first (12 to 16°) puts a held-out 15° hit outside.
        for row in p2["directional_samples"]:
            if row["hit"] and row["angle_deg"] > 0:
                row["angle_deg"] = 15
        self.assertEqual("direction", directional_shapes(casts, [p1, p2])[20]["kind"])

    def test_stale_facing_cannot_widen_a_repeated_volley_or_reassign_a_hit(self):
        def sequence(fight):
            seq = [volley(1000 + k * 900, 20 + k * 10) for k in range(5)]
            for c in seq[0]:
                c["ability"] = 73
            for index in (1, 3):
                for c in seq[index]:
                    c["facing"] += 50  # +0.50 radians
            # One second-volley source lagged. Every source lags on the last.
            seq[1][-1]["facing"] -= 50
            for c in seq[-1]:
                c["facing"] += 50
            readings = {}
            for cast, offset in [(seq[2][fight % 2], -8), (seq[4][2 + fight % 2], 10 - degrees(.5))]:
                # Last volley really struck at the original caster direction +10°.
                pull(fight, cast, offset, 60)
            for angle in (-14, 14):
                point = (100 + 50 * cos(radians(angle)), 200 + 50 * sin(radians(angle)))
                readings.setdefault(seq[2][0]["event"], []).append(CastPosition(8, point, [901], [], True, False))
            casts = [c for wave in seq for c in wave]
            peer = {"report_code": "Example", "fight_id": fight, "start_epoch_ms": fight,
                    "directional_samples": directional_samples(casts, readings, [seq])}
            return seq, casts, peer

        seq, casts, p1 = sequence(1)
        _, _, p2 = sequence(2)
        shapes = directional_shapes(casts, [p1, p2], [seq])
        last = shapes[seq[4][0]["event"]]
        self.assertEqual("alternating", last["axis_model"])
        self.assertAlmostEqual(90 + degrees(.5), last["facing_deg"])
        self.assertAlmostEqual(90, last["heading_deg"])
        self.assertAlmostEqual(12, last["half_angle_deg"])
        self.assertEqual([c["event"] for c in seq[0] + seq[1]], last["phase_events"])
        self.assertEqual("direction", shapes[seq[0][0]["event"]]["kind"])
        self.assertNotIn("half_angle_bounds_deg", shapes[seq[0][0]["event"]])
        extra = {**seq[2][0], "time_ms": seq[2][0]["time_ms"] + 450, "event": 291, "facing": None}
        incomplete = directional_shapes([*casts, extra], [p1, p2], [seq])
        self.assertEqual("direction", incomplete[seq[4][0]["event"]]["kind"])
        seq[3][0]["facing"] += 30
        unrelated = directional_shapes(casts, [p1, p2], [seq])
        self.assertEqual("direction", unrelated[seq[4][0]["event"]]["kind"])

    def test_partial_packets_and_unmatched_positions_are_not_safe_or_hit_measurements(self):
        casts = volley()
        cast = casts[0]
        pull(1, cast, 12, 90)
        cast["hit_coordinates"]["120"]["calculated"]["time_ms"] += 1
        cast["hit_players"] = None
        readings = [CastPosition(8, (125, 213), [551], [], True, False)]
        self.assertEqual([], directional_samples(casts, {20: readings}))

    def _opening_and_repeats(self, fight, opening_angle=15, opening_radius=45, bad_origin=False):
        waves = [volley(1000 + k * 900, 200 + k * 10) for k in range(3)]
        for cast in waves[0]:
            cast["ability"] = 73
        for cast in waves[1]:
            cast["facing"] += 38
        if bad_origin:
            for cast in waves[0]:
                cast["position"] = [101, 200]
        peer = pull(fight, waves[2][fight % 2], -10, 60)
        pull(fight, waves[2][2 + fight % 2], 12, 70)

        def non_recipient(angle, radius, event):
            point = (100 + radius * cos(radians(angle)), 200 + radius * sin(radians(angle)))
            return CastPosition(19, point, [event], [], True, False)

        snapshots = {200: [non_recipient(opening_angle, opening_radius, 979)],
                     220: [non_recipient(-16, 50, 980), non_recipient(18, 50, 981)]}
        casts = [c for wave in waves for c in wave]
        peer["directional_samples"] = directional_samples(casts, snapshots, [waves])
        return waves, casts, peer

    def test_opening_controls_tighten_the_repeat_width_on_all_waves(self):
        waves, casts, first = self._opening_and_repeats(1)
        _, _, second = self._opening_and_repeats(2)
        shapes = directional_shapes(casts, [first, second], [waves])
        for shape in shapes.values():
            self.assertAlmostEqual(13.5, shape["half_angle_deg"])  # Repeats hit at 12°, opening misses at 15°.
            self.assertAlmostEqual(15, shape["half_angle_bounds_deg"][1])
        opening = shapes[200]
        self.assertEqual(("shared_sequence", 41), (opening["width_basis"], opening["width_ability"]))
        self.assertEqual([c["event"] for c in waves[0] + waves[1]], opening["phase_events"])
        self.assertNotIn("width_basis", shapes[210])
        for fight in (1, 2):
            self.assertIn(f"Example/fight {fight}/event 979", opening["evidence"])
            self.assertIn(f"Example/fight {fight}/event 213", opening["evidence"])

    def test_shared_width_requires_independent_opening_witnesses_in_reach_on_matching_grids(self):
        waves, casts, first = self._opening_and_repeats(1)
        for radius, bad_origin in ((120, False), (45, True)):
            with self.subTest(radius=radius, bad_origin=bad_origin):
                _, _, second = self._opening_and_repeats(2, opening_radius=radius, bad_origin=bad_origin)
                shape = directional_shapes(casts, [first, first, second], [waves])[200]
                self.assertEqual("direction", shape["kind"])
        _, _, second = self._opening_and_repeats(2)
        waves[2][0]["facing"] += 50  # A third orientation breaks the subject's two-grid sequence.
        self.assertEqual("direction", directional_shapes(casts, [first, second], [waves])[200]["kind"])

    def test_opening_counterexample_rejects_transfer_and_keeps_original_event(self):
        waves, casts, first = self._opening_and_repeats(1)
        _, _, second = self._opening_and_repeats(2, opening_angle=4)
        shapes = directional_shapes(casts, [first, second], [waves])
        self.assertEqual(("direction", "conflict"), (shapes[200]["kind"], shapes[200]["status"]))
        self.assertIn("Example/fight 2/event 979", shapes[200]["evidence"])
        self.assertEqual("cone", shapes[210]["kind"])

    def test_angular_scatter_cannot_distinguish_neighbouring_emitters(self):
        casts = volley()
        p1 = pull(1, casts[0], -48, 50)
        pull(1, casts[1], 48, 70)
        p1["directional_samples"] = directional_samples(casts, {})
        other = volley(first=120)
        p2 = pull(2, other[2], 0, 12)
        p2["directional_samples"] = directional_samples(other, {})
        self.assertTrue(all(s["kind"] == "direction" for s in directional_shapes(casts, [p1, p2]).values()))
