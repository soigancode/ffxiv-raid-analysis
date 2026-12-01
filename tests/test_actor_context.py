import unittest

from raid_analysis.engine import observe
from raid_analysis.mechanics.actor_context import peer_cast_sources
from raid_analysis.mechanics.radial_map import map_frames


class ActorContextTests(unittest.TestCase):
    def setUp(self):
        self.fight = {"id": 2, "encounterID": 3, "difficulty": 7, "hasEcho": False, "size": 1,
                      "standardComposition": True, "startTime": 5000, "endTime": 6000, "inProgress": False,
                      "kill": False, "friendlyPlayers": [5], "enemyNPCs": [{"id": 14}]}
        self.peer = {**self.fight, "id": 1, "enemyNPCs": [{"id": 14}, {"id": 18}]}
        self.report = {"code": "trial", "startTime": 50000, "fights": [self.fight, self.peer],
                       "masterData": {"actors": [{"id": 5, "subType": "Scholar"}],
                                      "npcs": [{"id": 14}, {"id": 18}], "abilities": [{"gameID": 12, "name": "Flare"}]}}

    def test_wave_from_same_report_actor_reaches_geometry_with_roster_and_event_evidence(self):
        cast = {"timestamp": 5100, "type": "cast", "abilityGameID": 10, "sourceID": 14, "packetID": 1,
                "sourceResources": {"x": 0, "y": 0}}
        wave = {**cast, "timestamp": 5500, "abilityGameID": 12, "sourceID": 18, "sourceInstance": 1,
                "packetID": 2, "sourceResources": {"x": 20, "y": 40}}
        events = [cast, wave, {**wave, "sourceInstance": 2, "packetID": 3, "sourceResources": {"x": -20, "y": 40}},
                  {"type": "heal", "timestamp": 5500, "sourceID": 5, "targetID": 5, "amount": 1,
                   "targetResources": {"x": 20, "y": 50, "hitPoints": 50, "maxHitPoints": 100}}]
        result = observe(self.report, self.fight, events)
        frames = map_frames(result, {"status": 1, "carriers": []}, result["resolved_casts"][0], 200, 1, 600)
        frame, = [f for f in frames if f["time_ms"] == 500]
        self.assertEqual([(c["event"], c["instance"], c["name"], c["hit_players"], c["roster_evidence"])
                          for c in frame["casts"]], [(2, 1, "Flare", 0, [1]), (3, 2, "Flare", 0, [1])])
        self.assertEqual([s["offset"] for s in result["cast_miss_samples"]], [[0, 10], [40, 10]])
        self.assertNotIn("12", result["abilities"])

    def test_missing_catalogue_accepts_typed_hostile_evidence_and_conflicts_disqualify(self):
        self.assertEqual(peer_cast_sources(self.report, self.fight), {18: [1]})
        master = self.report["masterData"]
        self.assertEqual(peer_cast_sources({**self.report, "masterData": {"actors": master["actors"]}}, self.fight),
                         {18: [1]})
        # A roster substitution in the same variant preserves report-local NPC identity.
        self.assertEqual(peer_cast_sources({**self.report, "fights": [{**self.peer, "friendlyPlayers": [99]}]},
                                           self.fight), {18: [1]})
        for change in ({"hasEcho": True}, {"difficulty": None}, {"size": 2}, {"encounterID": 4},
                       {"friendlyPlayers": [18]}, {"friendlyNPCs": [{"id": 18}]}, {"friendlyPets": [{"id": 18}]},
                       {"enemyPets": [{"id": 18}]}, {"standardComposition": False}):
            with self.subTest(change=change):
                report = {**self.report, "fights": [self.fight, {**self.peer, **change}]}
                self.assertEqual(peer_cast_sources(report, self.fight), {})
        for npc in ({"id": 18, "petOwner": 5}, {"id": 77, "name": "Same name"}):
            self.assertEqual(peer_cast_sources({**self.report, "masterData": {**master, "npcs": [npc]}}, self.fight), {})
