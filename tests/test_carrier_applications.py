import unittest

from raid_analysis.engine import analyse, learn, observe
from raid_analysis.mechanics.cast_context import nearby_statuses


def application(at, player, *, ability: int | None = 61, kind="applydebuff", **fields):
    return {"timestamp": at, "type": kind, "sourceID": -1, "targetID": player, "abilityGameID": ability, **fields}


def observed(events):
    fight = {"id": 12, "encounterID": 9, "startTime": 0, "endTime": 50000, "hasEcho": False,
             "difficulty": 2, "size": 3, "kill": True, "inProgress": False, "friendlyPlayers": [1, 2, 3],
             "enemyNPCs": []}
    master = {"actors": [{"id": n, "subType": job} for n, job in ((1, "Monk"), (2, "Sage"), (3, "Warrior"))],
              "abilities": [{"gameID": n, "name": "Mark"} for n in [61, 62]]}
    return observe({"code": "sample", "startTime": 0, "masterData": master}, fight, events)


def overlap(first_at):
    return {"closing": True, "first_ms": first_at, "second_ms": first_at + 400,
            "carrier_removals": [{"ability": 61, "name": "Mark", "time_ms": first_at - 10},
                                 {"ability": 61, "name": "Mark", "time_ms": first_at + 380}]}


class CarrierApplicationsTests(unittest.TestCase):
    def test_first_real_applications_per_recipient_and_per_local_occurrence(self):
        obs = observed([
            application(9999, 3), application(10000, 1), application(10000, 2), application(10000, 1),
            application(11000, 1), application(10500, 3), application(10000, 3, ability=62),
            application(10000, 3, kind="applydebuffstack"), application(10000, 3, kind="refreshdebuff"),
            application(19990, 3), application(20500, 2),
            application(10000, 7), application(10000, 3, simulated=True), application(10000, 3, ability=None),
            application(39000, 2),
        ])
        self.assertEqual([r["event"] for r in obs["status_applications"]], [1, 2, 3, 4, 7, 6, 5, 10, 11, 15])
        findings = [overlap(20000), overlap(20000), overlap(40000)]
        self.assertEqual(nearby_statuses(obs, findings), [
            {"time_ms": 10000, "ability": 61, "name": "Mark", "players": [1, 2], "events": [2, 3, 4]},
            {"time_ms": 10500, "ability": 61, "name": "Mark", "players": [3], "events": [6]},
            {"time_ms": 39000, "ability": 61, "name": "Mark", "players": [2], "events": [15]},
        ])

    def test_no_inference_from_a_tie_a_name_or_an_unconfirmed_carrier(self):
        obs = observed([application(19800, 1, ability=62), application(19990, 1), application(21000, 2)])
        finding = overlap(20000)
        self.assertEqual(nearby_statuses(obs, [finding]), [])
        obs = observed([application(19800, 1)])
        for options in ({"closing": False}, {"carrier_removals": []},
                        {"carrier_removals": [finding["carrier_removals"][0],
                                              {**finding["carrier_removals"][1], "ability": 62}]}):
            with self.subTest(options=options):
                self.assertEqual(nearby_statuses(obs, [{**finding, **options}]), [])
        self.assertEqual(nearby_statuses({}, [finding]), [])
        self.assertEqual(analyse(obs, learn([obs]))["nearby_statuses"], [])
