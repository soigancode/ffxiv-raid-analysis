import unittest

from raid_analysis.engine import analyse, learn, observe
from raid_analysis.mechanics.cast_context import nearby_casts, resolved_casts
from raid_analysis.service import mechanic_timeline


def event(kind, at, packet, **fields):
    return {"timestamp": at, "type": kind, "sourceID": 60, "abilityGameID": 31,
            "packetID": packet, **fields}


def cast(at, packet, **fields):
    return event("cast", at, packet, **fields)


def damage(at, packet, player, *, amount=50, **fields):
    return event("damage", at, packet, targetID=player, amount=amount, **fields)


def extract(events, players=(1, 2)):
    rows = sorted(((e["timestamp"], i, e) for i, e in enumerate(events, 1)),
                  key=lambda row: (row[0], row[1]))
    return resolved_casts(rows, set(players), {50, 60})


class CastContextTests(unittest.TestCase):
    def test_adjacent_zero_application_with_both_cast_snapshots_has_one_recipient(self):
        snapshots = {"sourceInstance": 4, "sourceResources": {"x": 10, "y": 20, "hitPoints": 99},
                     "targetResources": {"x": 12, "y": 24, "hitPoints": 100}}
        report = {"code": "Example", "startTime": 500_000, "masterData": {
            "abilities": [{"gameID": 31, "name": "Pulse"}], "actors": [{"id": n, "subType": "Monk"} for n in (1, 2)]}}
        fight = {"id": 1, "encounterID": 15, "difficulty": 7, "hasEcho": False, "kill": False, "inProgress": False,
                 "startTime": 0, "endTime": 5000, "friendlyPlayers": [1, 2], "size": 2, "enemyNPCs": [{"id": 60}]}
        earlier, current = observe(report, fight, [
            cast(100, 91, targetID=2, sourceInstance=4), damage(240, 91, 2, sourceInstance=4, absorbed=50, amount=0),
            cast(2000, 93, targetID=1, **snapshots), damage(2000, None, 1, **snapshots, amount=0, hitType=10)
        ])["resolved_casts"]
        self.assertEqual((earlier["hit_players"], earlier["hits"]), (1, [[2, 2]]))
        self.assertEqual(earlier["hit_amounts"], {"2": 0})
        self.assertEqual((current["hit_players"], current["hits"]), (1, [[1, 4]]))
        self.assertEqual(current["hit_times_ms"], {"4": 2000})
        self.assertEqual(current["hit_amounts"], {"4": 0})
        self.assertEqual(current["hit_coordinates"], {"4": {"position": [12, 24], "link_basis": "cast_snapshot"}})

    def test_packetless_application_needs_a_unique_complete_cast_snapshot(self):
        readings = {"sourceInstance": 4, "sourceResources": {"x": 10, "y": 20},
                    "targetResources": {"x": 12, "y": 24, "hitPoints": 100}}
        current = cast(2000, 93, targetID=1, **readings)
        zero = damage(2000, None, 1, **readings, amount=0, hitType=10)
        for label, sequence in {
            "different target HP": [current, {**zero, "targetResources": {**readings["targetResources"], "hitPoints": 50}}],
            "missing caster position": [current, {**zero, "sourceResources": None}],
            "different recipient": [current, {**zero, "targetID": 2}],
            "different target instance": [{**current, "targetInstance": 1}, {**zero, "targetInstance": 2}],
            "later damage": [current, {**zero, "timestamp": 2001}],
            "positive damage": [current, {**zero, "amount": 1}],
            "explicit miss": [current, {**zero, "hitType": 0}],
            "unknown hit type": [current, {**zero, "hitType": None}],
            "calculation alone": [current, {**zero, "type": "calculateddamage"}],
            "intervening row": [current, event("heal", 2000, 99), zero],
            "duplicate loose application": [current, zero, zero],
            "coincident casts": [current, zero, {**current, "packetID": 95}],
            "ambiguous source instance": [current, zero, {**current, "sourceInstance": None}],
            "earlier unfulfilled target": [cast(1100, 90, targetID=1, sourceInstance=4), current, zero],
            "earlier unmatched calculation": [cast(1100, 90, targetID=-1, sourceInstance=4),
                                               event("calculateddamage", 1100, 90, targetID=1, sourceInstance=4),
                                               current, zero],
        }.items():
            with self.subTest(case=label):
                result = next(c for c in extract(sequence) if c["packet"] == 93)
                self.assertIsNone(result["hit_players"])
                self.assertEqual(result["hits"], [])

    def test_target_coordinates_from_a_unique_calculation_and_its_later_damage(self):
        source = {"x": 80, "y": 90}
        group = extract([
            cast(100, 4, sourceResources=source),
            event("calculateddamage", 100, 4, targetID=1, sourceResources=source, targetResources={"x": 0, "y": 2}),
            event("calculateddamage", 105, 4, targetID=2, sourceResources=source),
            damage(250, 4, 2, sourceResources=source, targetResources={"x": True, "y": 2}),
            damage(260, 4, 1, sourceResources=source, targetResources={"x": 3, "y": -4}),
        ])
        self.assertEqual(group[0]["hit_coordinates"], {
            "4": {"calculated": {"time_ms": 105, "event": 3, "position": None}},
            "5": {"position": [3, -4], "calculated": {"time_ms": 100, "event": 2, "position": [0, 2]}}})
        self.assertEqual(group[0]["hit_times_ms"], {"4": 250, "5": 260})

    def test_an_ambiguous_or_late_calculation_cannot_position_a_confirmed_hit(self):
        point = {"x": 3, "y": 5}
        groups = extract([
            cast(10, 4), cast(10, 5),
            event("calculateddamage", 10, 4, targetID=1, targetResources=point),
            event("calculateddamage", 10, 4, targetID=1, targetResources={"x": 7, "y": 2}),
            damage(20, 4, 1, targetResources=point),
            damage(20, 4, 2, targetResources=point),
            event("calculateddamage", 30, 4, targetID=2, targetResources=point),
            event("calculateddamage", 10, 5, targetID=1, targetResources=point),
            damage(11, 5, 1, targetResources=point), damage(15, 5, 1, targetResources=point),
        ])
        self.assertEqual(groups[0]["hit_coordinates"], {"5": {"position": [3, 5]}, "6": {"position": [3, 5]}})
        self.assertEqual(groups[1]["hit_coordinates"], {"9": {"position": [3, 5]}, "10": {"position": [3, 5]}})

    def test_cast_instances_share_a_display_group_but_link_by_exact_packet_and_instance(self):
        group = extract([
            cast(10, 5, sourceInstance=1), cast(10, 5, sourceInstance=2), cast(10, 6),
            damage(80, 5, 1, sourceInstance=1), damage(81, 5, 1, sourceInstance=2),
            event("damage", 82, 5, targetID=2, sourceInstance=2, amount=0), damage(83, 6, 1, simulated=True),
            event("calculateddamage", 10, 6, targetID=1), damage(90, 6, 2, tick=True),
            damage(90, 6, 50), cast(9, 6, simulated=True), cast(5, 7, sourceID=1),
            event("begincast", 0, 6),
        ])
        # Packet 6 has a calculated recipient but no linked damage application.
        # A clean packet with neither kind of event has a known zero instead.
        self.assertEqual([c["hit_players"] for c in group], [1, 2, None])
        self.assertEqual(extract([cast(10, 7)])[0]["hit_players"], 0)
        self.assertEqual([c["hits"] for c in group], [[[1, 4]], [[1, 5], [2, 6]], []])
        self.assertEqual(group[1]["hit_times_ms"], {"5": 81, "6": 82})
        self.assertEqual(group[1]["hit_amounts"], {"5": 50, "6": 0})
        f = {"closing": True, "first_ms": 10, "second_ms": 10, "first_cast_event": 1, "second_cast_event": 2}
        context, = nearby_casts({"resolved_casts": group, "abilities": {"31": {"name": "Pulse"}}}, [f])
        self.assertEqual((context["count"], context["hit_players"]), (3, None))
        known, = nearby_casts({"resolved_casts": group[:2], "abilities": {"31": {"name": "Pulse"}}}, [f])
        self.assertEqual(known["hit_players"], 2)
        self.assertEqual((context["cast_events"], context["damage_events"]), ([1, 2, 3], [4, 5, 6]))

    def test_unidentified_hits_and_duplicate_packets_leave_counts_unknown(self):
        group = extract([
            cast(10, 3, sourceInstance=1), cast(10, 3, sourceInstance=2),
            damage(11, 3, 1, sourceInstance=1), damage(12, 3, 2),
            cast(10, 4), cast(10, 4), damage(11, 4, 1),
            cast(12, None), cast(11, 8, sourceInstance=3), damage(12, None, 1, sourceInstance=2),
            cast(20, 9), damage(17, 9, 2),
        ])
        by_event = {c["event"]: c for c in group}
        self.assertEqual(by_event[1]["hits"], [[1, 3]])
        self.assertIsNone(by_event[1]["hit_players"])
        for n in (2, 5, 6, 8, 11):
            self.assertIsNone(by_event[n]["hit_players"], n)
        self.assertEqual(by_event[9]["hit_players"], 0)
        self.assertIsNone(extract([cast(10, 2)], players=[])[0]["hit_players"])
        f = {"closing": True, "first_ms": 10, "second_ms": 10, "first_cast_event": 1, "second_cast_event": 2}
        groups = nearby_casts({"resolved_casts": group, "abilities": {"31": {"name": "Pulse"}}}, [f])
        self.assertEqual(groups[0]["count"], 3)
        self.assertIsNone(groups[0]["hit_players"])
        self.assertEqual(groups[0]["damage_events"], [3])

    def test_display_window_and_source_distances_require_matching_original_anchor_samples(self):
        origin = {"x": 3, "y": 4}
        events = [cast(20_000, 1, sourceResources=origin), cast(25_000, 2, sourceResources=origin),
                  cast(10_000, 3, sourceResources={"x": 6, "y": 8}),
                  cast(10_000, 4, sourceResources={"x": 3, "y": 13}),
                  cast(9_999, 5), cast(35_000, 6, targetResources=origin),
                  cast(35_001, 7), cast(10_000, 8, abilityGameID=32, sourceResources=origin),
                  cast(10_000, 9, sourceID=50, sourceResources=origin)]
        a = {"closing": True, "first_ms": 20_000, "second_ms": 25_000, "first_cast_event": 1, "second_cast_event": 2}
        earlier = {"closing": False, "first_ms": 9_999, "second_ms": 10_000, "first_cast_event": 5, "second_cast_event": 3}
        names = {"31": {"name": "Pulse"}, "32": {"name": "Pulse"}}
        observation = {"resolved_casts": extract(events), "abilities": names}
        groups = nearby_casts(observation, [a, a, earlier])
        self.assertEqual([(g["time_ms"], g["source"], g["ability"]) for g in groups],
                         [(10_000, 50, 31), (10_000, 60, 31), (10_000, 60, 32),
                          (20_000, 60, 31), (25_000, 60, 31), (35_000, 60, 31)])
        self.assertEqual(groups[1]["distance_range"], [5, 9])
        self.assertEqual(groups[1]["origin_events"], [1, 2])
        self.assertIsNone(groups[-1]["distance_range"])
        self.assertEqual(nearby_casts(observation, [earlier]), [])
        for changes in ({"x": 0, "y": 0}, {}, {"x": True, "y": 0}, {"x": float("inf"), "y": 3}):
            with self.subTest(changes=changes):
                events[1]["sourceResources"] = changes
                observation["resolved_casts"] = extract(events)
                self.assertTrue(all(g["distance_range"] is None and not g["origin_events"]
                                    for g in nearby_casts(observation, [a])))
        self.assertTrue(all(g["distance_range"] is None for g in nearby_casts(observation, [{**a, "second_cast_event": 40}])))

    def test_analysis_cites_original_cast_damage_and_shared_position_events_separately(self):
        origin = {"x": 4, "y": 4}
        raw = [cast(28_000, 9, sourceID=50, sourceResources={"x": -2, "y": -4}),
               cast(30_000, 7, sourceResources=origin)]
        for player in (1, 2):
            raw.extend([event("applydebuff", 30_002, 7, targetID=player, abilityGameID=90, extraAbilityGameID=31),
                        damage(30_006, 7, player)])
        raw.append(cast(31_000, 8, sourceResources=origin))
        for player in (1, 2):
            raw.extend([event("removedebuff", 31_001, None, abilityGameID=90, targetID=player),
                        damage(31_020, 8, player, overkill=10),
                        {"timestamp": 31_100, "type": "death", "targetID": player}])
        report = {"code": "sample", "startTime": 1_000_000, "masterData": {
            "abilities": [{"gameID": 31, "name": "Pulse"}], "actors": [
                {"id": 1, "subType": "Warrior"}, {"id": 2, "subType": "Scholar"}]}}
        fight = {"id": 1, "encounterID": 2, "difficulty": 3, "hasEcho": False, "startTime": 1000, "endTime": 33_000,
                 "friendlyPlayers": [1, 2], "enemyNPCs": [{"id": 50}, {"id": 60}], "size": 2,
                 "kill": False, "inProgress": False}
        obs = observe(report, fight, raw)
        context = analyse(obs, learn([obs]))["nearby_casts"]
        first, second, third = context
        prefix = "sample/fight 1/event "
        self.assertEqual(first["time_ms"], 27_000)
        self.assertEqual(first["cast_evidence"], [prefix + "1"])
        self.assertEqual(first["damage_evidence"], [])
        self.assertEqual(first["distance_range"], [10, 10])
        self.assertEqual(first["origin_evidence"], [prefix + "2", prefix + "7"])
        self.assertEqual(second["hit_players"], 2)
        self.assertEqual(third["evidence"], [prefix + n for n in ("7", "9", "12")])


class CastWaveSummaryTests(unittest.TestCase):
    def setUp(self):
        self.groups = []
        for time, source, count, span, events in (
                (9_000, 80, 1, [0, 0], ["a"]), (10_000, 80, 1, [0, 0], ["b"]),
                (10_500, 60, 2, [4, 7], ["c", "d"]), (11_500, 60, 3, [9, 11], ["e", "f", "g"]),
                (13_000, 60, 2, [12, 18], ["h", "i"])):
            self.groups.append({"time_ms": time, "source": source, "ability": 31, "name": "Pulse",
                                "count": count, "distance_range": span, "cast_evidence": events,
                                "damage_evidence": [], "origin_evidence": ["a", "b"], "evidence": events,
                                "hit_players": 0})

    def summaries(self, groups):
        timeline = mechanic_timeline({"nearby_casts": groups, "enemy_names": {60: "Echo"}})
        return [row for row in timeline if " waves (" in row[1]]

    def test_summarises_only_same_origin_successive_waves_and_deduplicates_sources(self):
        unrelated = {**self.groups[3], "source": 75, "cast_evidence": ["x", "y", "z"]}
        summary, = self.summaries([*reversed(self.groups), unrelated])
        self.assertEqual(summary[0], 10_500)
        self.assertEqual(summary[1], "Echo · Pulse in 3 waves (2, 3, 2 casts), each farther from the "
                                     "overlapping casts. No linked player hits in these waves.")
        self.assertEqual(summary[2], list("cdefghiab"))
        for count, hits in ((None, []), (1, ["j"])):
            with self.subTest(count=count):
                middle = {**self.groups[3], "hit_players": count, "damage_evidence": hits,
                          "evidence": ["e", "f", "g", *hits]}
                summary, = self.summaries([*self.groups[:3], middle, self.groups[4]])
                self.assertNotIn("No linked", summary[1])
                self.assertEqual(summary[2], list("cdefg") + hits + list("hiab"))

    def test_suppresses_unmeasured_intervening_groups_and_unrelated_or_ambiguous_sequences(self):
        for changes in ({"count": 1}, {"source": 61}, {"ability": 32}, {"distance_range": [7, 11]},
                        {"distance_range": None}, {"distance_range": [30, 31]}, {"origin_evidence": []},
                        {"origin_evidence": ["a", "x"]}, {"cast_evidence": ["e"]}):
            with self.subTest(changes=changes):
                middle = {**self.groups[3], **changes}
                self.assertEqual(self.summaries([*self.groups[:3], middle, self.groups[4]]), [])
        unmeasured = {**self.groups[4], "time_ms": 12_000, "distance_range": None, "origin_evidence": []}
        self.assertEqual(self.summaries([*self.groups, unmeasured]), [])
        self.groups[1]["time_ms"] = 60_000
        self.groups[-1]["time_ms"] = 61_000
        self.assertEqual(self.summaries(self.groups), [])
