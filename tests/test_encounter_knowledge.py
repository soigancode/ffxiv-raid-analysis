import unittest
from copy import deepcopy

from raid_analysis.engine import observe
from raid_analysis.mechanics.encounter_knowledge import (
    encounter_context, match_facts, merge_facts, project_facts, summarise_cohort,
)


def observation(cast_ms, damage_ms):
    return {
        "report_code": "PrivateReport", "fight_id": 98, "start_epoch_ms": 8765432,
        "abilities": {"31": {"name": "Private label", "cast": {"time_ms": cast_ms, "event": 82},
                             "damage": {"time_ms": damage_ms, "event": 85}}},
        "resolved_casts": [{"ability": 31, "time_ms": cast_ms, "event": 82}],
        "attack_packets": [{"ability": 31, "event": 82, "player": 703,
                            "applied": [{"ability": 47, "event": 84, "player": 705}]}],
        "radial_episodes": [{"status": 19, "anchors": [{"ability": 11, "event": 41}],
                             "carriers": [{"player": 703, "application_event": 43}]}],
    }


def circle(speed):
    return {"kind": "expanding_circle", "status": 19, "status_name": "Private label",
            "anchor": {"ability": 11, "source": 709, "time_ms": 1030, "position": [301, 502]},
            "alternative_anchors": [{"ability": 13}, {"ability": 11}],
            "speed_per_second": speed, "onset_ms": 1000, "validation": {"peer_pulls": 5, "subject_samples": 4},
            "consequences": [{"attack_id": 31, "effect_id": 47, "duration_range_ms": [300, 410],
                              "peer_witnesses": [{"pull": 98}]}],
            "evidence": ["PrivateReport/fight 98/event 41"]}


class EncounterKnowledgeTests(unittest.TestCase):
    def test_context_retains_known_game_settings_without_log_identity(self):
        fight = {"id": 98, "encounterID": 3, "difficulty": 7, "hasEcho": False, "size": 2}
        report = {"code": "PrivateReport", "masterData": {"gameVersion": 1}}
        expected = {"encounter_id": 3, "difficulty": 7, "has_echo": False, "party_size": 2,
                    "game_version": 1, "standard_composition": None}
        self.assertEqual(encounter_context(report, fight), expected)
        self.assertEqual(encounter_context({**report, "code": "Another"}, {**fight, "id": 11}), expected)
        self.assertNotEqual(encounter_context(report, {**fight, "standardComposition": True}), expected)
        self.assertNotEqual(encounter_context(report, {**fight, "hasEcho": True}), expected)
        for field in ("size", "difficulty", "encounterID", "hasEcho"):
            with self.subTest(field=field):
                self.assertIsNone(encounter_context(report, {**fight, field: None}))
        self.assertIsNone(encounter_context({}, fight))
        self.assertIsNone(encounter_context({"masterData": None}, fight))

    def test_projection_drops_sources_and_only_archives_fitted_circles(self):
        obs = observation(0, 821)
        self.assertEqual(project_facts(obs)["expanding_circles"], {})
        self.assertEqual(project_facts(obs, {"radial_findings": [{**circle(10), "validation": {}}]})
                         ["expanding_circles"], {})
        observed = project_facts(obs, {"radial_findings": [circle(10), circle(7)]})
        self.assertEqual(observed, {
            "abilities": {"31": {"first_cast_range_ms": [0, 0], "first_damage_range_ms": [821, 821]}},
            "applied_statuses": [[31, 47]],
            "expanding_circles": {"19": {"11": {"alternative_anchors": [13], "speed_range_per_second": [7, 10],
                                                "player_timer_competitive": False,
                                                "onset_offset_range_ms": [-30, -30], "followup_effects": [
                                                    {"attack_id": 31, "effect_id": 47, "duration_range_ms": [300, 410]},
                                                ]}}},
        })
        self.assertEqual(project_facts({"players": [703], "outcome": "wipe"}), {})
        self.assertEqual(summarise_cohort([]), {})

    def test_merging_repeated_and_overlapping_batches_only_extends_the_known_envelope(self):
        first = project_facts(observation(150, 860), {"radial_findings": [circle(6)]})
        later = observation(280, 300)
        later["abilities"]["31"]["damage"] = None
        later["abilities"]["37"] = {"cast": None, "damage": {"time_ms": 900, "event": 19}}
        later["attack_packets"][0]["applied"].append({"ability": 51, "event": 86})
        fit = {**circle(9), "onset_ms": 1140, "alternative_anchors": [], "consequences": [
            {"attack_id": 31, "effect_id": 51}, {"attack_id": 31, "effect_id": 47, "duration_range_ms": [250, 400]}]}
        fit["validation"]["player_timer_competitive"] = True
        second = project_facts(later, {"radial_findings": [fit]})
        original = deepcopy(first)
        combined = merge_facts(first, second)
        self.assertEqual(first, original)
        self.assertEqual(combined, merge_facts(second, first))
        self.assertEqual(combined, merge_facts(combined, second))
        self.assertEqual(combined, merge_facts(combined, combined))
        self.assertEqual(combined, {
            "abilities": {"31": {"first_cast_range_ms": [150, 280], "first_damage_range_ms": [860, 860]},
                          "37": {"first_cast_range_ms": None, "first_damage_range_ms": [900, 900]}},
            "applied_statuses": [[31, 47], [31, 51]],
            "expanding_circles": {"19": {"11": {"alternative_anchors": [13], "speed_range_per_second": [6, 9],
                                                "player_timer_competitive": True,
                                                "onset_offset_range_ms": [-30, 110], "followup_effects": [
                                                    {"attack_id": 31, "effect_id": 47, "duration_range_ms": [250, 410]},
                                                    {"attack_id": 31, "effect_id": 51, "duration_range_ms": None},
                                                ]}}},
        })

    def test_matches_require_current_ability_effect_packet_and_status_with_candidate_anchor(self):
        archived = project_facts(observation(150, 860), {"radial_findings": [circle(10)]})
        names = {11: "Opening", 19: "Ring", 31: "Release", 47: "Exposed"}
        fresh = observation(180, 810)
        fresh["resolved_casts"][0]["event"] = 1
        fresh["attack_packets"][0]["event"] = 1
        fresh["attack_packets"][0]["applied"][0]["event"] = 3
        fresh["radial_episodes"][0]["anchors"][0]["event"] = 4
        matches = match_facts(fresh, archived, names)
        self.assertEqual(matches["abilities"], [{
            "ability_id": 31, "name": "Release", "current_cast_ms": 180, "first_cast_range_ms": [150, 150],
            "current_damage_ms": 810, "first_damage_range_ms": [860, 860], "cast_event": 1, "damage_event": 85,
        }])
        self.assertEqual(matches["applied_statuses"], [{"attack_id": 31, "attack_name": "Release",
                         "status_id": 47, "status_name": "Exposed", "cast_event": 1, "application_event": 3}])
        self.assertEqual(matches["expanding_circles"], [{
            "status_id": 19, "status_name": "Ring", "anchor_id": 11, "anchor_name": "Opening", "anchor_event": 4,
            "speed_range_per_second": [10, 10], "onset_offset_range_ms": [-30, -30],
            "player_timer_competitive": False,
            "alternative_anchors": [{"ability_id": 13, "name": "Ability 13"}],
            "followup_effects": [{"attack_id": 31, "attack_name": "Release", "effect_id": 47,
                                  "effect_name": "Exposed", "duration_range_ms": [300, 410]}],
        }])
        fresh["abilities"] = {}
        fresh["attack_packets"][0]["applied"][0]["ability"] = 19
        fresh["radial_episodes"][0]["anchors"][0]["ability"] = 13
        self.assertEqual(match_facts(fresh, archived, names), {})

    def test_one_status_with_two_primary_anchors_keeps_its_distinct_shapes_and_effects(self):
        slow = circle(3)
        fast = {**circle(18), "anchor": {"ability": 17, "time_ms": 970}, "alternative_anchors": [],
                "onset_ms": None, "consequences": [{"attack_id": 51, "effect_id": 57}]}
        archived = merge_facts(project_facts({}, {"radial_findings": [slow]}),
                               project_facts({}, {"radial_findings": [fast]}))
        obs = {"radial_episodes": [{"status": 19, "anchors": [{"ability": 17, "event": 1}, {"ability": 11, "event": 2}]}]}
        matches = match_facts(obs, archived, {})["expanding_circles"]
        self.assertEqual([(m["anchor_id"], m["speed_range_per_second"], m["onset_offset_range_ms"],
                           [(e["attack_id"], e["effect_id"]) for e in m["followup_effects"]]) for m in matches],
                         [(11, [3, 3], [-30, -30], [(31, 47)]), (17, [18, 18], None, [(51, 57)])])

    def test_cast_and_damage_times_are_only_compared_with_the_same_kind_of_observation(self):
        cast_only = {"abilities": {"31": {"cast": {"time_ms": 181, "event": 1}}},
                     "resolved_casts": [{"ability": 31, "time_ms": 181, "event": 1}]}
        damage_only = {"abilities": {"31": {"damage": {"time_ms": 230, "event": 2}}}}
        self.assertEqual(match_facts(cast_only, project_facts(damage_only), {}), {})
        self.assertEqual(match_facts(damage_only, project_facts(cast_only), {}), {})

    def test_only_real_casts_from_hostiles_on_this_pulls_roster_supply_first_cast_times(self):
        fight = {"id": 1, "encounterID": 3, "difficulty": 7, "hasEcho": False, "size": 1, "startTime": 1000,
                 "endTime": 2000, "kill": False, "inProgress": False, "friendlyPlayers": [5], "enemyNPCs": [{"id": 9}]}
        peer = {**fight, "id": 2, "enemyNPCs": [{"id": 10}]}
        report = {"code": "Sample", "startTime": 8000, "masterData": {"abilities": []}, "fights": [fight, peer]}
        cast = {"type": "cast", "sourceID": 9, "timestamp": 1100, "abilityGameID": 31}
        events = [{**cast, "simulated": True}, {**cast, "sourceID": 10, "timestamp": 1120},
                  {**cast, "abilityGameID": 37, "simulated": True}, {**cast, "timestamp": 1240},
                  {**cast, "type": "damage", "abilityGameID": 41, "targetID": 5, "amount": 0},
                  {**cast, "timestamp": 1400}]
        obs = observe(report, fight, events)
        archived = project_facts(obs)
        self.assertEqual(archived["abilities"], {"31": {"first_cast_range_ms": [240, 240], "first_damage_range_ms": None}})
        match, = match_facts(obs, archived, {})["abilities"]
        self.assertEqual((match["current_cast_ms"], match["cast_event"]), (240, 4))
        unsupported = observe(report, fight, events[:3])
        self.assertEqual(project_facts(unsupported), {})
        self.assertEqual(match_facts(unsupported, archived, {}), {})
