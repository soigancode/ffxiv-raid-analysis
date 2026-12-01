import unittest
from copy import deepcopy

from raid_analysis import engine
from raid_analysis.mechanics.cast_avoidance import attach_avoidable_hits, clear_cast_groups


def pull(number, *, clear=False):
    return {"report_code": "Trial", "fight_id": number, "start_epoch_ms": 100000 * number,
            "outcome": "clear" if clear else "wipe", "encounter_id": 88, "difficulty": 7,
            "has_echo": False, "classified_roster": True, "party_size": 2, "players": [2, 4], "abilities": {}}


def cast(number, instance, at):
    return {"source": 13, "ability": 55, "instance": instance, "event": number, "time_ms": at,
            "position": [instance * 40, 4], "hit_players": 0, "hits": []}


def point(at, event, hp):
    return {"event": event, "time_ms": at, "hp": hp, "max_hp": 100}


class AvoidableCastTests(unittest.TestCase):
    def setUp(self):
        self.subject = {**pull(1), "resolved_casts": [cast(20, 1, 20000), cast(21, 2, 20000)]}
        self.peer = {**pull(2, clear=True), "resolved_casts": [cast(7, 1, 20100), cast(8, 2, 20100)],
                     "map_health": {"2": [point(20090, 4, 90), point(20799, 14, 80)],
                                    "4": [point(20100, 5, 95), point(20895, 15, 85)]}}
        one, two = deepcopy(self.subject["resolved_casts"])
        hit = {"event": 24, "player": 2, "time_ms": 20600, "amount": 20}
        effect = {"cast_event": 20, "hit_event": 24, "after": point(20600, 24, 50)}
        one.update(hits=[hit], hit_players=1, footprint={"status": "bounded"})
        two.update(footprint={"status": "bounded"})
        self.frame = {"casts": [one, two], "time_ms": 20000, "health_outcomes": [effect]}
        self.finding = {"anchor": {"event": 10}, "map_frames": [self.frame]}

    def apply(self, peer=None, subject=None):
        other = self.peer if peer is None else peer
        annotated = deepcopy(self.finding)
        controls = engine.learn([other])["reach_pulls"]
        attach_avoidable_hits([annotated], subject or self.subject, controls)
        return annotated["map_frames"][0]["casts"][0]["hits"][0].get("avoidable_evidence", [])

    def test_positive_hit_after_a_whole_party_miss_has_original_evidence(self):
        self.assertEqual(self.apply(), ["Trial/fight 1/event 20", "Trial/fight 1/event 21", "Trial/fight 1/event 24",
                                        "Trial/fight 2/event 7", "Trial/fight 2/event 8", "Trial/fight 2/event 4",
                                        "Trial/fight 2/event 5", "Trial/fight 2/event 14", "Trial/fight 2/event 15"])
        # Independent arenas can rotate the instances while preserving the all-party result.
        self.peer["resolved_casts"][1]["position"] = [-30, 80]
        self.assertTrue(self.apply())

    def test_compare_unique_occurrences_before_selecting_a_successful_outcome(self):
        for who in ("peer", "subject"):
            data = deepcopy(self.peer if who == "peer" else self.subject)
            nearby = [cast(60, 6, 22000), cast(61, 7, 22000)]
            nearby[0].update(hit_players=1, hits=[[4, 90]])
            data["resolved_casts"].extend(nearby)
            self.assertFalse(self.apply(**{who: data}))
        for different in ({"outcome": "wipe"}, {"start_epoch_ms": self.subject["start_epoch_ms"]},
                          {"has_echo": True}, {"players": [2, 5]}, {"party_size": 3}, {"classified_roster": False}):
            self.assertFalse(self.apply({**self.peer, **different}))
        self.assertFalse(self.apply(subject={**self.subject, "classified_roster": False}))

    def test_partial_wave_or_another_player_soaking_precludes_a_comparison(self):
        for changes in ({"hit_players": None}, {"hits": [[4, 35]], "hit_players": 1},
                        {"position": None}, {"instance": 1}, {"time_ms": 35000}):
            with self.subTest(changes=changes):
                peer = deepcopy(self.peer)
                peer["resolved_casts"][1].update(changes)
                self.assertFalse(self.apply(peer))
        # A map can omit an instance with no usable position. The original wave is wider.
        original = {**self.subject, "resolved_casts": [*self.subject["resolved_casts"], cast(19, 3, 20000)]}
        self.assertFalse(self.apply(subject=original))
        self.frame["casts"][0].pop("footprint")
        self.assertFalse(self.apply())

    def test_all_clear_party_members_have_to_be_alive_through_the_subject_delay(self):
        for field in ("map_deaths", "map_zero_hp"):
            blocked = {**self.peer, field: [{"player": 4, "time_ms": 20200, "end_ms": 20400}]}
            self.assertFalse(self.apply(blocked))
        for end in (point(20400, 15, 85), point(20900, 15, 0), {"time_ms": 20900, "event": 15}):
            peer = deepcopy(self.peer)
            peer["map_health"]["4"][-1] = end
            self.assertFalse(self.apply(peer))
        peer = deepcopy(self.peer)
        # Exact fractions are disputed but every original record establishes life.
        peer["map_health"]["4"][-1] = {"time_ms": 20900, "events": [15, 16],
                                      "readings": [point(20900, 15, 85), point(20900, 16, 86)]}
        self.assertIn("Trial/fight 2/event 16", self.apply(peer))
        peer["map_health"]["4"][-1]["readings"][0]["hp"] = 0
        self.assertFalse(self.apply(peer))
        del peer["map_health"]["4"]
        self.assertFalse(self.apply(peer))

    def test_subject_survival_is_measured_on_the_applied_hit_and_continues_through_sibling_hits(self):
        outcome = self.frame["health_outcomes"][0]
        for after in (None, point(20600, 24, 0), point(20600, 23, 80), point(20620, 24, 20)):
            outcome["after"] = after
            self.assertFalse(self.apply())
        outcome["after"] = point(20600, 24, 50)
        outcome["after_conflict_events"] = [23, 24]
        self.assertFalse(self.apply())
        self.subject["map_health"] = {"2": [{"time_ms": 20600, "events": [23, 24],
                                            "readings": [point(20600, 23, 70), point(20600, 24, 50)]}]}
        self.assertIn("Trial/fight 1/event 23", self.apply())
        self.subject["map_health"]["2"][0]["readings"][0]["hp"] = 0
        self.assertFalse(self.apply())
        del outcome["after_conflict_events"]
        one, two = self.frame["casts"]
        one["hits"][0]["amount"] = 0
        self.assertFalse(self.apply())
        one["hits"][0]["amount"] = 20
        two.update(hits=[{"event": 25, "player": 2, "time_ms": 20605, "amount": 40}], hit_players=1)
        self.frame["health_outcomes"].append({"cast_event": 21, "hit_event": 25, "after": point(20605, 25, 0)})
        self.assertFalse(self.apply())

    def test_single_positioned_anchor_can_use_a_full_party_miss(self):
        self.subject["resolved_casts"].pop()
        self.frame["casts"].pop()
        self.finding["anchor"]["event"] = 20
        self.peer["resolved_casts"].pop()
        self.assertTrue(self.apply())
        self.peer["map_health"]["2"][0]["time_ms"] = 10
        self.assertFalse(self.apply())
        self.peer["party_size"] = None
        self.assertEqual(clear_cast_groups(self.peer), [])
