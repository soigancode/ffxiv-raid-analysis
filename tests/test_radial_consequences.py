import unittest
from copy import deepcopy

from raid_analysis.mechanics.radial_consequences import consequence_summary


def pull(number, **overrides):
    return {"fight_id": number, "start_epoch_ms": number * 100_000, "report_code": "test",
            "players": [1, 2, 3], "party_size": 3, "difficulty": 3, "has_echo": False,
            "encounter_id": 2, **overrides}


def carrier(player, duration: float | None = 700):
    first = player * 10
    at = player * 1000
    return {"application_event": player, "player": player, "removal_ms": at, "removal_event": first,
            "excluded": None, "followup": {
                "source": 80, "ability": 23, "name": "Impact", "event": first + 1, "time_ms": at + 25,
                "hits": [{"player": player, "time_ms": at + 75, "event": first + 3, "amount": 100}],
                "effects": [{"player": player, "time_ms": at + 25, "event": first + 2,
                             "ability": 14, "name": "Aftershock", "duration_ms": duration, "kind": "applydebuff"}]}}


def episode(*carriers):
    return {"status": 16, "carriers": list(carriers)}


class ConsequenceSummaryTests(unittest.TestCase):
    def test_counts_eligible_removals_and_distinct_peers_with_cited_subject_durations(self):
        first, second = carrier(1), carrier(2, 755.5)
        second["followup"]["effects"][0]["kind"] = "refreshdebuff"
        subject = episode(first, second, {**carrier(3), "followup": None})
        comparison = episode(first, second, {**carrier(3), "excluded": "dispel"})
        peers = [(pull(i), comparison) for i in (2, 3, 4)]
        # One peer in the selected phase has three legitimate losses and no associated packet.
        unanswered = episode(*[{**carrier(p), "followup": None} for p in (1, 2, 3)])
        peers += [(pull(5), unanswered), (pull(2), comparison), (pull(1), subject),
                  (pull(7, has_echo=True), comparison), (pull(6, start_epoch_ms=200_000), comparison)]
        result, = consequence_summary(pull(1), subject, peers)
        self.assertEqual((result["source"], result["attack_id"], result["effect_id"]), (80, 23, 14))
        self.assertEqual((result["subject_matches"], result["subject_removals"]), (2, 3))
        self.assertEqual((result["peer_matches"], result["peer_removals"], result["peer_pulls"]), (6, 9, 3))
        self.assertEqual(result["duration_range_ms"], [700, 755.5])
        self.assertEqual([w["pull"] for w in result["peer_witnesses"]], [2, 3, 4])
        refs = [f"test/fight 1/event {i}" for i in [1, 10, 11, 12, 13, 2, 20, 21, 22, 23]]
        for p in (2, 3, 4):
            refs.extend(f"test/fight {p}/event {i}" for i in [1, 10, 11, 12, 13])
        self.assertEqual(result["evidence"], refs)

    def test_requires_a_majority_and_three_separate_matching_pulls(self):
        good = episode(carrier(1), carrier(2))
        missing = {**carrier(2), "followup": None}
        tied = episode(carrier(1), missing)
        self.assertEqual(consequence_summary(pull(1), good, [(pull(p), tied) for p in (2, 3, 4)]), [])
        self.assertEqual(consequence_summary(pull(1), good, [(pull(p), good) for p in (2, 3, 2, 3)]), [])

    def test_same_name_and_other_targets_cannot_supply_chain_evidence(self):
        subject = episode(carrier(1, duration=None))
        peers = [(pull(p), subject) for p in (2, 3, 4)]
        result, = consequence_summary(pull(1), subject, peers)
        self.assertIsNone(result["duration_range_ms"])
        for field, changes in [("effects", {"player": 2}), ("effects", {"kind": "applydebuffstack"}),
                               ("hits", {"amount": 0}), ("hits", {"player": 2}),
                               ("effects", {"ability": 27}), ("effects", {"time_ms": 2000}),
                               ("packet", {"source": 28}), ("packet", {"ability": 29})]:
            with self.subTest(field=field, changes=changes):
                changed = deepcopy(subject)
                packet = changed["carriers"][0]["followup"]
                if field == "packet":
                    packet.update(changes)
                else:
                    packet[field][0].update(changes)
                self.assertEqual(consequence_summary(pull(1), changed, peers), [])
