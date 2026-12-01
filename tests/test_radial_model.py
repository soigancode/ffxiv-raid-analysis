import unittest
from copy import deepcopy
from itertools import combinations
from unittest.mock import patch

from raid_analysis.mechanics.radial_model import _Point, _robust_line, radial_findings


def pull(n, *, pattern="circle", second_phase=False):
    players = [11, 12, 15, 19]
    observations = []
    for index in range(2 if second_phase else 1):
        phase = 10000 + index * 50000
        centre = [200 * n, -70 * n]
        anchor = {"time_ms": phase, "position": centre, "event": 10000 * index + 1,
                  "source": 97, "ability": 12, "name": "Reference"}
        carriers = []
        for i, (player, (dx, dy)) in enumerate(zip(players, [(1, 0), (0, 1), (-1, 0), (0, -1)])):
            # A schedule can mimic a growing front exactly at fixed assignments;
            # swap the durations between phases to exercise occurrence-specific controls.
            shift = index if pattern == "scheduled" else n
            radius = (1 + (i + shift) % 4) * 4
            delay = 100 * radius
            if pattern == "timer":
                delay = 1200
            if pattern == "plane":
                delay = 2000 + 60 * radius * dx
            if pattern == "contracting":
                delay = 2200 - 100 * radius
            removal = phase + delay
            x, y = centre[0] + radius * dx, centre[1] + radius * dy
            base = 10000 * index + 100 * (i + 1)
            times = sorted({*range(phase - 200, removal + 151, 100), removal})
            positions = [{"time_ms": at, "event": base + 6 + j, "position": [x, y], "independent": True}
                         for j, at in enumerate(times)]
            carriers.append({"player": player, "application_event": base, "removal_ms": removal,
                             "removal_event": base + 1, "excluded": None, "positions": positions,
                             "followup": {"event": base + 2, "time_ms": removal + 40, "ability": 78,
                                          "name": "Discharge", "source": 98,
                                          "hits": [{"player": player, "event": base + 3,
                                                    "time_ms": removal + 41, "amount": 222}],
                                          "effects": [{"player": player, "ability": 59, "name": "Exposed",
                                                       "duration_ms": 320, "event": base + 4,
                                                       "time_ms": removal + 40, "end_event": base + 5,
                                                       "end_ms": removal + 360}]}})
        observations.append({"time_ms": phase - 200, "status": 54, "status_name": "Mark",
                             "anchors": [anchor], "carriers": carriers})
    return {"report_code": "Synthetic", "encounter_id": 45, "difficulty": 6, "has_echo": False,
            "start_epoch_ms": 100000 * n, "fight_id": n, "players": players, "party_size": len(players),
            "classified_roster": True, "radial_episodes": observations}


class RadialModelTests(unittest.TestCase):
    def setUp(self):
        self.peers = [pull(n) for n in range(1, 6)]
        self.subject = pull(8)

    def test_translated_origins_and_swapped_assignments_predict_a_new_pull(self):
        finding, = radial_findings(self.subject, [self.subject, *self.peers])
        self.assertEqual(finding["kind"], "expanding_circle")
        self.assertEqual(finding["anchor"]["position"], [1600, -560])
        self.assertAlmostEqual(finding["speed_per_second"], 10)
        self.assertEqual(finding["onset_ms"], 10000)
        validation = finding["validation"]
        self.assertEqual(validation["radial_fit"], "least_squares")
        self.assertEqual((validation["peer_pulls"], validation["samples"], validation["radial_mae_ms"]),
                         (5, 20, 0))
        self.assertGreater(validation["plane_mae_ms"], 0)
        self.assertGreater(validation["player_timer_mae_ms"], 0)
        carrier = finding["carriers"][0]
        self.assertEqual(carrier["crossing_ms"], [10300, 10400])
        self.assertEqual(carrier["contact_status"], "bracketed")
        self.assertEqual(carrier["followup"]["effects"][0]["duration_ms"], 320)
        self.assertIn("Synthetic/fight 8/event 105", carrier["evidence"])
        self.assertIn("Synthetic/fight 2/event 101", finding["evidence"])
        release, = [f for f in finding["map_frames"] if f["time_ms"] == 10400]
        self.assertAlmostEqual(release["radius"], 4)
        self.assertEqual(release["removals"], [101])
        self.assertEqual(len(release["players"]), 4)
        for sample in release["players"]:
            self.assertIn(f"Synthetic/fight 8/event {sample['event']}", finding["evidence"])

    def test_peer_selected_robust_line_with_separately_held_out_errors(self):
        # Two delayed observations at radius 16. The other 18 satisfy t = 100r.
        for peer in self.peers[:2]:
            carrier = max(peer["radial_episodes"][0]["carriers"], key=lambda c: c["removal_ms"])
            carrier["removal_ms"] += 600
            carrier["positions"][-1]["time_ms"] = carrier["removal_ms"]
            carrier["followup"] = None
        subject_duplicate = {**self.subject, "fight_id": 91}
        peer_duplicate = {**self.peers[0], "fight_id": 92}
        finding, = radial_findings(self.subject, [subject_duplicate, peer_duplicate, *reversed(self.peers)])
        self.assertEqual(finding["validation"]["radial_fit"], "median_slope")
        self.assertEqual((finding["onset_ms"], finding["speed_per_second"]), (10000, 10))
        self.assertEqual(finding["validation"]["peer_pulls"], 5)
        self.assertEqual(finding["validation"]["subject_radial_mae_ms"], 0)
        # With one pull withheld, the four remaining favour the ordinary line.
        # Each delayed test pull has errors 30, 15, 60, 495; each clean one
        # has errors 60, 30, 120, 210. Using the final fit here would give 60.
        self.assertEqual(finding["validation"]["radial_mae_ms"], (2 * 150 + 3 * 105) // 5)

    def test_median_slope_bounds_pair_count_and_is_insensitive_to_input_order(self):
        points = [_Point(1, 1, r, 0, 2 * r + 7 + (150 if r % 11 == 0 else 0), 0, r, r)
                  for r in range(1, 401)]
        with patch("raid_analysis.mechanics.radial_model.combinations", wraps=combinations) as pairs:
            self.assertEqual(_robust_line(points), (7, 2))
            self.assertEqual(_robust_line(points[::-1]), (7, 2))
        self.assertEqual(pairs.call_count, 2)
        for call in pairs.call_args_list:
            self.assertLessEqual(len(call.args[0]), 64)

    def test_timer_directional_contracting_and_per_player_schedules_abstain(self):
        for pattern in ("timer", "plane", "contracting", "scheduled"):
            with self.subTest(pattern=pattern):
                examples = [pull(n, pattern=pattern, second_phase=True) for n in range(1, 7)]
                self.assertEqual(radial_findings(examples[-1], examples), [])

    def test_map_position_history_changes_dots_without_changing_contact_evidence(self):
        original, = radial_findings(self.subject, self.peers)
        carrier = self.subject["radial_episodes"][0]["carriers"][0]
        track = [{"time_ms": 9000, "event": 700, "position": [4000, -3000]},
                 {"time_ms": 10500, "event": 701, "position": [-4000, 3000]}]
        subject = {**self.subject, "map_positions": {str(carrier["player"]): track}}
        updated, = radial_findings(subject, self.peers)
        self.assertEqual(updated["validation"], original["validation"])
        self.assertEqual(updated["carriers"], original["carriers"])
        frame, = [f for f in updated["map_frames"] if f["time_ms"] == 10400]
        dot, = [p for p in frame["players"] if p["player"] == carrier["player"]]
        self.assertEqual(dot, {**track[0], "player": carrier["player"]})

    def test_finding_includes_unlinked_effects_of_the_linked_type_and_their_boundary_evidence(self):
        interval = {"player": 12, "ability": 59, "name": "Exposed", "event": 991, "time_ms": 9990,
                    "duration_ms": 4000, "end_ms": 10400, "end_event": 992}
        subject = {**self.subject, "map_effect_intervals": [
            interval, {**interval, "end_ms": 10000}, {**interval, "time_ms": 20000, "end_ms": 21000},
            {**interval, "ability": 60}, {**interval, "player": 99},
        ]}
        finding, = radial_findings(subject, self.peers)
        self.assertEqual(finding["effect_intervals"], [interval])
        self.assertIn("Synthetic/fight 8/event 991", finding["evidence"])
        self.assertIn("Synthetic/fight 8/event 992", finding["evidence"])

    def test_finding_preserves_original_timer_and_interruption_evidence_with_legacy_carriers(self):
        episode, = self.subject["radial_episodes"]
        episode["carriers"][0]["duration_ms"] = 8300
        for pull in [self.subject, *self.peers]:
            pull["players"].append(24)
            pull["party_size"] += 1
        episode["carriers"].append({**episode["carriers"][0], "player": 24, "duration_ms": 14000,
                                    "excluded": "life_boundary", "exclusion_events": [981],
                                    "timer_uncertain_ms": 10375, "timer_uncertain_event": 980})
        finding, = radial_findings(self.subject, self.peers)
        self.assertEqual(finding["time_ms"], episode["time_ms"])
        timed, legacy, *_, interrupted = finding["carriers"]
        self.assertEqual((timed["duration_ms"], timed["timer_uncertain_ms"]), (8300, None))
        self.assertEqual((legacy["duration_ms"], legacy["timer_uncertain_ms"]), (None, None))
        self.assertEqual((interrupted["duration_ms"], interrupted["timer_uncertain_ms"]), (14000, 10375))
        self.assertIn("Synthetic/fight 8/event 980", interrupted["evidence"])
        self.assertIn("Synthetic/fight 8/event 981", interrupted["evidence"])

    def test_excludes_self_duplicates_incomplete_rosters_and_incompatible_variants(self):
        peer = self.peers[0]
        for impostor in ({**peer, "fight_id": 60}, {**peer, "fight_id": 61, "start_epoch_ms": 77, "has_echo": True},
                         {**peer, "fight_id": 62, "start_epoch_ms": 78, "classified_roster": False}):
            self.assertEqual(radial_findings(self.subject, [*self.peers[:2], self.subject, impostor]), [])
        self.assertEqual(radial_findings({**self.subject, "party_size": 5}, self.peers), [])
        self.assertEqual(radial_findings({**self.subject, "classified_roster": False}, self.peers), [])

    def test_explicit_dispel_keeps_its_own_evidence_and_cannot_supply_contact_or_followup(self):
        for example in [self.subject, *self.peers]:
            example["players"].append(24)
            example["party_size"] = 5
            episode, = example["radial_episodes"]
            extra = {**episode["carriers"][0], "player": 24, "excluded": "dispel", "exclusion_events": [981]}
            episode["carriers"].append(extra)
        finding, = radial_findings(self.subject, self.peers)
        removed = finding["carriers"][-1]
        self.assertEqual(removed["contact_status"], "excluded")
        self.assertIsNone(removed["crossing_ms"])
        self.assertIsNone(removed["followup"])
        self.assertIn("Synthetic/fight 8/event 981", removed["evidence"])
        self.assertEqual(finding["validation"]["subject_samples"], 4)

    def test_unseen_contradictory_or_one_sided_removals_cannot_self_validate(self):
        self.assertEqual(radial_findings(pull(8, pattern="timer"), self.peers), [])
        episode, = self.subject["radial_episodes"]
        for carrier in episode["carriers"]:
            for sample in carrier["positions"]:
                sample["position"][0] = 1700
        self.assertEqual(radial_findings(self.subject, self.peers), [])

    def test_first_crossing_requires_independent_continuous_positions_and_armed_status(self):
        episode = self.subject["radial_episodes"][0]
        sparse, earlier, circular, conflicting = episode["carriers"]
        sparse["positions"] = sparse["positions"][-2:]
        earlier["positions"][4]["position"] = list(episode["anchors"][0]["position"])
        for sample in circular["positions"]:
            sample["independent"] = False
        conflicting["position_conflicts"] = [{"time_ms": 10120, "events": [762, 763]}]
        finding, = radial_findings(self.subject, self.peers)
        self.assertEqual([c["contact_status"] for c in finding["carriers"]],
                         ["insufficient_positions", "earlier_inside", "insufficient_positions", "insufficient_positions"])
        self.assertTrue(all(c["crossing_ms"] is None for c in finding["carriers"]))

    def test_duplicate_cast_identity_and_co_located_alternative_anchors(self):
        for example in [*self.peers, self.subject]:
            anchors = example["radial_episodes"][0]["anchors"]
            anchors.append({**anchors[0], "ability": 13, "event": 2})
        finding, = radial_findings(self.subject, self.peers)
        self.assertEqual([a["event"] for a in finding["alternative_anchors"]], [2])
        anchors = self.subject["radial_episodes"][0]["anchors"]
        anchors[1]["position"] = [1300, -600]
        self.assertEqual(radial_findings(self.subject, self.peers), [])
        anchors.extend(deepcopy(anchors))
        self.assertEqual(radial_findings(self.subject, self.peers), [])
