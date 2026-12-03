import unittest

from test_tower_map import cast, fail, hit, maps, observation, wave


def point(at, player, xy, hp=100):
    return {"type": "movement", "timestamp": at, "sourceID": player,
            "sourceResources": {"x": xy[0], "y": xy[1], "hitPoints": hp, "maxHitPoints": 100}}


def samples(near=(23, 84), other=(26, 88)):
    occupied, empty = wave(1000, 1, -1, 10)
    # This player is explicitly targeted. The original, same-time damage event
    # supplies their position even though zero damage lacks a packet identifier.
    zero = {**hit(1000, 1, occupied), "amount": 0,
            "targetResources": {"x": near[0], "y": near[1], "hitPoints": 100, "maxHitPoints": 100}}
    zero.pop("packetID")
    return [occupied, empty, zero, point(800, 2, other), point(1400, 2, other)]


class TowerRadiusTests(unittest.TestCase):
    def test_pools_both_centres_and_uses_explicit_zero_and_stationary_bystander(self):
        rows = [*samples(), *fail()]
        subject, peer = [observation(n, rows) for n in (1, 2)]
        estimate = maps(subject, peer)[0]["radius_estimate"]
        self.assertEqual((estimate["status"], estimate["lower"], estimate["upper"]), ("conditional", 5, 10))
        inner = estimate["witnesses"]["selected"]
        outer = estimate["witnesses"]["unselected"]
        self.assertEqual((inner["cast_event"], inner["basis"], inner["position_events"]), (1, "exact", [3]))
        self.assertEqual((outer["cast_event"], outer["basis"], outer["position_events"]), (1, "stationary", [4, 5]))
        self.assertEqual(estimate["holdout"],
                         dict(pulls=2, decisive_selected=2, decisive_unselected=6, ambiguous=0, errors=0))
        self.assertEqual(estimate["pull_count"], 2)

    def test_deduplicates_both_player_and_comparison_pull_and_respects_variants(self):
        rows = [*samples(), point(1000, 2, (26, 88)), point(1000, 2, (26, 88)), *fail()]
        subject, peer = [observation(n, rows) for n in (1, 2)]
        same_pull = {**subject, "fight_id": 88}
        wrong_variant = {**peer, "has_echo": True}
        self.assertEqual(maps(subject, same_pull, wrong_variant)[0]["radius_estimate"]["status"], "limited")
        estimate = maps(subject, peer, {**peer, "fight_id": 99})[0]["radius_estimate"]
        self.assertEqual((estimate["selected_count"], estimate["unselected_count"]), (2, 6))
        self.assertEqual(estimate["witnesses"]["unselected"]["basis"], "exact")

    def test_positive_health_and_stationary_coordinates_can_come_from_different_packets(self):
        rows = samples()[:3]
        for at in (800, 1400):
            coords = {"type": "cast", "timestamp": at, "sourceID": 2, "targetID": 12,
                      "sourceResources": {"x": 26, "y": 88}}
            hp = {"type": "heal", "timestamp": at, "sourceID": 1, "targetID": 2, "amount": 10,
                  "targetResources": {"hitPoints": 50, "maxHitPoints": 100}}
            rows.extend([coords, hp])
        subject = observation(1, rows)
        sample, = subject["tower_radius_samples"][0]["unselected"]
        self.assertEqual((sample["basis"], sample["position_events"]), ("stationary", [4, 6, 5, 7]))

    def test_preserves_an_exact_target_at_the_companion_origin(self):
        near, far = wave(1000, 1, 2, 10)
        subject = observation(1, [near, far, point(1000, 1, (20, 82)), point(1000, 2, (23, 24)), *fail()])
        controls = observation(2, [*samples(near=(20, 81)), *fail()])
        estimate = maps(subject, controls)[0]["radius_estimate"]
        self.assertEqual(estimate["status"], "conditional")
        self.assertEqual((estimate["lower"], estimate["witnesses"]["selected"]["cast_event"]), (5, 2))

    def test_local_position_can_contradict_compatible_peers_even_if_cast_target_received_zero(self):
        subject = observation(1, [*samples(near=(47, 116)), *fail()])
        peers = [observation(n, [*samples(), *fail()]) for n in (2, 3)]
        estimate = maps(subject, *peers)[0]["radius_estimate"]
        self.assertEqual((estimate["status"], estimate["reason"], estimate["lower"], estimate["upper"]),
                         ("contradicted", "overlapping_distances", 45, 10))
        self.assertEqual(estimate["witnesses"]["selected"]["fight_id"], 1)
        self.assertGreater(estimate["holdout"]["errors"], 0)

    def test_bystander_brackets_cannot_cross_disagreement_a_life_boundary_or_sampling_limit(self):
        base = samples()
        alternatives = [[point(1400, 2, (80, 90))], [point(1000, 2, (24, 86)), point(1000, 2, (25, 86))],
                        [{"timestamp": 900, "type": "death", "targetID": 2}], [point(900, 2, (26, 88), hp=0)],
                        [{"type": "resurrect", "targetID": 2, "timestamp": 950}]]
        for extra in alternatives:
            with self.subTest(extra=extra):
                obs = observation(1, [*base, *extra])
                self.assertFalse(any(s["player"] == 2 for c in obs["tower_radius_samples"] for s in c["unselected"]))
        for after in (point(2001, 2, (26, 88)), point(1400, 2, (27, 88)), point(1400, 2, (26, 88), hp=0)):
            obs = observation(1, [*base[:-1], after])
            self.assertFalse(any(s["player"] == 2 for c in obs["tower_radius_samples"] for s in c["unselected"]))

    def test_extra_packet_recipient_prevents_a_single_target_fit_and_is_never_an_outside_witness(self):
        occupied, companion = wave(1000, 1, -1, 10)
        rows = [occupied, companion, point(1000, 1, (23, 84)), point(1000, 2, (26, 88)), hit(1100, 2, occupied),
                *fail()]
        subject = observation(1, rows)
        record = subject["tower_radius_samples"][0]
        self.assertEqual((record["selected_player"], record["other_hits"], record["unselected"]), (1, [[2, 5]], []))
        peer = observation(2, [*samples(), *fail()])
        estimate = maps(subject, peer)[0]["radius_estimate"]
        self.assertEqual((estimate["status"], estimate["reason"]), ("limited", "additional_recipients"))
        self.assertEqual(estimate["other_hits"][0]["hits"], [[2, 5]])

    def test_unlinked_receipt_only_makes_its_own_player_a_potential_recipient(self):
        occupied, companion = wave(1000, 1, -1, 10)
        early = [occupied, companion, point(1000, 1, (23, 84)), point(1000, 2, (26, 88)), hit(1100, 1, occupied)]
        later = cast(2000, 1, 1, 90, 30, 80)
        unlinked = {**hit(2000, 1, later), "amount": 0}
        unlinked.pop("packetID")
        for player, expected in ((1, [2]), (2, [])):
            with self.subTest(player=player):
                obs = observation(1, [*early, later, {**unlinked, "targetID": player}])
                first = obs["resolved_casts"][0]
                self.assertIsNone(first["hit_players"])
                self.assertEqual(first["unresolved_recipients"], [[player, 7]])
                self.assertEqual([p["player"] for p in obs["tower_radius_samples"][0]["unselected"]], expected)
        # Without a cast packet even the set of linked and potential recipients is incomplete.
        occupied.pop("packetID")
        obs = observation(1, [*early, unlinked])
        self.assertEqual(obs["tower_radius_samples"][0]["unselected"], [])

    def test_unknown_cast_packet_or_environment_cast_with_recorded_hits(self):
        first, companion = wave(1000, -1, 1, 10)
        events = [first, companion, point(1000, 1, (23, 24)), hit(1100, 1, first), *fail()]
        subject = observation(1, events)
        finding = maps(subject, observation(2, [*samples(), *fail()]))[0]["radius_estimate"]
        self.assertEqual(finding["reason"], "additional_recipients")
        self.assertTrue(any(c["selected_player"] == -1 and c["hits"] == [[1, 4]] for c in finding["other_hits"]))

    def test_unknown_simulated_or_unresolved_empty_casts_cannot_supply_a_negative(self):
        unknown = cast(1000, 3, 99, 91, 20, 80)
        empty = cast(1000, 4, -1, 91, 21, 20)
        calculated = {**hit(1100, 2, empty), "type": "calculateddamage"}
        observed = observation(1, [unknown, empty, point(1000, 1, (20, 20)), calculated])
        self.assertEqual(observed["tower_radius_samples"], [])
        rows = [*samples()]
        rows[1] = {**rows[1], "simulated": True}
        self.assertEqual(observation(2, rows)["tower_radius_samples"], [])
