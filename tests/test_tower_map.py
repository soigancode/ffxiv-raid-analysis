import unittest

from raid_analysis import engine
from raid_analysis.mechanics.map_party import MapParty


def cast(at, instance, target, ability, packet, y):
    return {"type": "cast", "timestamp": at, "sourceID": 12, "sourceInstance": instance, "targetID": target,
            "abilityGameID": ability, "packetID": packet, "sourceResources": {"x": 20, "y": y}}


def wave(at, first_target, second_target, first_packet):
    return [cast(at, 1, first_target, 90, first_packet, 80),
            cast(at, 2, second_target, 90, first_packet + 1, 20)]


def hit(at, player, action, lethal=False):
    return {**action, "type": "damage", "timestamp": at, "targetID": player, "amount": 100 if lethal else 10,
            "overkill": 10 if lethal else 0, "targetResources": {"hitPoints": 0 if lethal else 90, "maxHitPoints": 100}}


def fail():
    pair = wave(5800, -1, 2, 30)
    followup = cast(6200, 1, -1, 50, 40, 80)
    return [*pair, hit(5890, 2, pair[1]), followup, hit(6450, 1, followup, True), hit(6450, 2, followup, True),
            *[{"type": "death", "timestamp": 6500, "targetID": p, "killerID": 12,
               "killerInstance": 1, "killingAbilityGameID": 50} for p in (1, 2)]]


def movement(at, player, x):
    return {"type": "movement", "timestamp": at, "sourceID": player,
            "sourceResources": {"x": x, "y": 45, "hitPoints": 100, "maxHitPoints": 100}}


def observation(number, events, *, clear=False, npcs=(), encounter=None):
    start = 25_000 * number
    master = {"abilities": [{"gameID": 90, "name": "Pair"}, {"gameID": 50, "name": "Flash"}],
              "actors": [{"id": n, "subType": "Monk"} for n in (1, 2)], "npcs": list(npcs)}
    fight = {"id": number, "encounterID": 10, "difficulty": 7, "hasEcho": False, "kill": clear,
             "inProgress": False, "startTime": start, "endTime": start + (25_000 if clear else 7000),
             "friendlyPlayers": [1, 2], "size": 2, "name": encounter,
             "enemyNPCs": [{"id": 12}, *({"id": r["id"]} for r in npcs)]}
    report = {"code": "Example", "startTime": 500_000, "masterData": master}
    return engine.observe(report, fight, [{**e, "timestamp": start + e["timestamp"]} for e in events])


def maps(subject, *peers):
    return engine.analyse(subject, engine.learn(peers))["tower_maps"]


class TowerMapTests(unittest.TestCase):
    def test_boss_coordinates_follow_the_party_damaged_enemy_among_same_name_helpers(self):
        npcs = [{"id": 13, "name": "Warden"}, {"id": 14, "name": "Warden"}]
        start = {"timestamp": 900, "type": "damage", "sourceID": 1, "targetID": 13, "amount": 100,
                 "targetResources": {"x": 20, "y": 45}}
        end = {"timestamp": 1300, "type": "refreshbuff", "sourceID": 13, "targetID": 13,
               "sourceResources": {"x": 60, "y": 65}}
        helper = {**end, "timestamp": 1000, "sourceID": 14, "targetID": 14, "sourceInstance": 3,
                  "sourceResources": {"x": 100, "y": 100}}
        exact = {**end, "timestamp": 5800, "sourceResources": {"x": 70, "y": 90}}
        rows = [start, end, helper, {**start, "timestamp": 1000, "simulated": True},
                *wave(1000, 1, 2, 10), exact, *fail()]
        obs = observation(1, rows, npcs=npcs, encounter="Warden")
        first, second, later = [frame["boss"] for frame in maps(obs)[0]["map_frames"]]
        self.assertEqual((first["actor"], first["instance"], first["identity_event"], first["identity_time_ms"]),
                         (13, None, 1, 900))
        self.assertEqual((first["method"], first["position"]), ("interpolated", [30, 50]))
        self.assertEqual([(s["event"], s["resource_side"]) for s in first["samples"]], [(1, "target"), (2, "source")])
        self.assertEqual((second["method"], second["position"], second["samples"][0]["event"]), ("exact", [70, 90], 7))
        self.assertEqual((later["method"], later["samples"][0]["time_ms"]), ("held", 5800))

        # Both candidates receive actual party damage. The encounter name alone cannot select one.
        ambiguous = observation(1, [*rows, {**start, "targetID": 14}], npcs=npcs, encounter="Warden")
        for frame in maps(ambiguous)[0]["map_frames"]:
            self.assertEqual((frame["boss"]["method"], frame["boss"]["position"]), ("unknown", None))

    def test_boss_samples_preserve_conflicts_and_never_cross_a_death_or_an_unknown_instance(self):
        npcs = [{"id": 13, "name": "Warden"}]
        start = {"timestamp": 900, "type": "damage", "sourceID": 1, "targetID": 13, "targetInstance": 2,
                 "amount": 7, "targetResources": {"x": 0, "y": 30}}
        other = {**start, "sourceID": 14, "targetResources": {"x": 15, "y": 30}}
        death = {"timestamp": 5000, "type": "death", "targetID": 13, "targetInstance": 2}
        life = {"timestamp": 6100, "type": "begincast", "sourceID": 13, "sourceInstance": 2,
                "sourceResources": {"x": 80, "y": 40}}
        events = [start, other, *wave(1000, 1, 2, 10), death, {**other, "timestamp": 5500}, life, *fail()]
        obs = observation(1, events, npcs=npcs, encounter="Warden")
        first, after_death, active = [f["boss"] for f in maps(obs)[0]["map_frames"]]
        self.assertEqual((first["position"], [s["event"] for s in first["samples"]]), (None, [1, 2]))
        self.assertIsNone(after_death["position"])
        self.assertEqual((active["method"], active["position"]), ("held", [80, 40]))
        # An unattributed damage packet cannot establish the instance of a numbered enemy.
        events[0] = {k: v for k, v in start.items() if k != "targetInstance"}
        ambiguous = observation(1, events, npcs=npcs, encounter="Warden")
        self.assertIsNone(maps(ambiguous)[0]["map_frames"][0]["boss"]["position"])

    def test_positions_origins_and_delayed_damage_are_tied_to_original_events(self):
        earlier = wave(1000, 1, 2, 10)
        damage_frame = {**movement(5890, 1, 50), "type": "calculateddamage", "targetID": 12}
        events = [*earlier, movement(2000, 1, 0), movement(5710, 1, 20), movement(5800, 2, 80),
                  damage_frame, *fail()]
        subject = observation(1, events)
        finding, = maps(subject)
        first, missed, later = finding["map_frames"]
        self.assertEqual([(f["kind"], f["time_ms"]) for f in (first, missed, later)],
                         [("towers", 1000), ("towers", 5800), ("followup", 6200)])
        self.assertEqual(finding["anchor"]["event"], 7)
        south, north = missed["towers"]
        self.assertEqual((south["direction"], south["position"], south["target_kind"], south["hits"]),
                         ("south", [20, 80], "no_player", []))
        self.assertEqual((north["direction"], north["position"], north["target"], north["hit_players"]),
                         ("north", [20, 20], 2, 1))
        self.assertEqual((north["hits"][0]["event"], north["hits"][0]["time_ms"]), (9, 5890))
        self.assertFalse(any("radius" in c for c in missed["towers"]))
        self.assertEqual([(p["event"], p["time_ms"], p["position"]) for p in missed["players"]],
                         [(4, 5710, [20, 45]), (5, 5800, [80, 45])])
        next_sample, = missed["next_positions"]
        self.assertEqual((next_sample["event"], next_sample["time_ms"], next_sample["position"],
                          next_sample["resource_side"], next_sample["event_type"]),
                         (6, 5890, [50, 45], "source", "calculateddamage"))
        self.assertEqual(later["towers"], missed["towers"])
        self.assertEqual([(c["event"], c["time_ms"], c["position"]) for c in later["casts"]], [(10, 6200, [20, 80])])
        self.assertFalse(later["dead_players"])
        self.assertEqual([(o["player"], o["hit_ms"], o["pre_hit"]["hp"], o["after"]["hp"], o["death_ms"])
                          for o in later["health_outcomes"]], [(1, 6450, 100, 0, 6500), (2, 6450, 90, 0, 6500)])

    def test_conflict_blocks_interpolation_and_dead_players_do_not_return_on_later_dots(self):
        events = [movement(500, 1, 3), {"type": "death", "timestamp": 610, "targetID": 1},
                  movement(980, 2, 18), movement(980, 2, 22), *wave(1000, 1, 2, 10),
                  movement(1100, 2, 30), *fail()]
        finding, = maps(observation(1, events))
        first = finding["map_frames"][0]
        self.assertEqual(first["dead_players"], [1])
        self.assertEqual(first["dead_positions"][0]["event"], 1)
        self.assertEqual(first["players"], [])
        self.assertEqual(first["position_conflicts"], [{
            "player": 2, "time_ms": 980, "events": [3, 4],
            "following": {"player": 2, "time_ms": 1100, "event": 7, "position": [30, 45],
                          "resource_side": "source", "event_type": "movement", "tick": False},
            "readings": [
                {"event": 3, "position": [18, 45], "event_type": "movement", "resource_side": "source"},
                {"event": 4, "position": [22, 45], "event_type": "movement", "resource_side": "source"}]}])
        self.assertEqual(first["next_positions"], [])

    def test_disputed_position_cannot_borrow_coordinates_across_a_life_boundary_or_the_frame_window(self):
        readings = [{"event": 2, "position": [5, 5]}, {"event": 3, "position": [8, 8]}]
        conflict = {"time_ms": 900, "events": [2, 3], "readings": readings}
        after = {"time_ms": 1010, "event": 4, "position": [9, 9]}
        subject = {"players": [1], "map_positions": {"1": [conflict, after]}}
        frame = MapParty(subject, []).at(1000, 1008)
        self.assertNotIn("following", frame["position_conflicts"][0])
        for boundary in (1005, 1010):
            with self.subTest(boundary=boundary):
                party = MapParty({**subject, "recoveries": [{"time_ms": boundary, "player": 1}]}, [])
                frame = party.at(1000, 2000)
                self.assertEqual(frame["position_conflicts"], [{"player": 1, **conflict}])
                self.assertEqual(frame["next_positions"], [])
                self.assertFalse(party.at(boundary, 2000)["position_conflicts"])

    def test_repeated_outcomes_allow_a_clear_and_a_double_miss_with_simultaneous_followups(self):
        controls = [observation(n, [*wave(1000, 2, 1, 10), *fail()]) for n in (1, 2)]
        safe = observation(3, [movement(950, 1, 60), *wave(1000, 1, 2, 70)], clear=True)
        self.assertEqual(maps(safe, controls[0], {**controls[0], "fight_id": 8}), [])
        self.assertEqual(maps(safe, controls[0], {**controls[1], "has_echo": True}), [])
        finding, = maps(safe, *controls)
        frame, = finding["map_frames"]
        self.assertEqual(frame["players"][0]["position"], [60, 45])
        self.assertEqual([c["event"] for c in frame["towers"]], [2, 3])
        self.assertEqual({e["fight_id"] for e in finding["comparison_evidence"]}, {1, 2})

        flashes = [cast(2500, 1, -1, 50, 42, 80), cast(2500, 2, -1, 50, 43, 20)]
        double = observation(5, [*wave(2000, -1, -1, 20), movement(2000, 1, 50), *flashes,
                                 *[hit(2600, player, c) for player in (1, 2) for c in flashes]], clear=True)
        missed, followup = maps(double, *controls)[0]["map_frames"]
        self.assertEqual([(c["target_kind"], c["hit_players"]) for c in missed["towers"]], [("no_player", 0)] * 2)
        self.assertEqual(missed["players"][0]["event"], 3)
        self.assertEqual([c["event"] for c in followup["casts"]], [4, 5])
        self.assertEqual([c["event"] for c in followup["towers"]], [1, 2])
        self.assertEqual({h["hit_event"] for h in followup["health_outcomes"]}, {6, 7, 8, 9})

    def test_four_original_cast_origins_or_interrupted_followup_block_a_pair_interpretation(self):
        subject = observation(1, fail())
        four = [cast(5800, n, None, 90, 100 + n, n * 10) for n in range(1, 5)]
        other = observation(2, four)
        self.assertEqual(maps(subject, other), [])
        self.assertTrue(maps(subject, {**other, "has_echo": True}))
        self.assertEqual(maps(observation(3, [*four, *[{**e, "timestamp": e["timestamp"] + 200} for e in fail()]])), [])
        blocked = observation(4, [*fail(), cast(6000, 1, 1, 88, 52, 80)])
        self.assertEqual(maps(blocked), [])
