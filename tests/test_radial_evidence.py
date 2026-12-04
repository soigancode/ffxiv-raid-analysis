import unittest

from raid_analysis.engine import observe
from raid_analysis.mechanics.map_health import hit_health_outcomes, map_health_history
from raid_analysis.mechanics.radial_map import map_frames


def event(at, kind, **fields):
    return {"timestamp": at, "type": kind, **fields}


def given(player, **fields):
    return event(500, "applydebuff", targetID=player, sourceID=-1, abilityGameID=70, **fields)


def ended(at, player):
    return event(at, "removedebuff", targetID=player, sourceID=-1, abilityGameID=70)


def observation(raw, size=3):
    roster = list(range(1, size + 1))
    fight = {"id": 1, "encounterID": 40, "difficulty": 12, "startTime": 400, "endTime": 100_000,
             "friendlyPlayers": roster, "enemyNPCs": [{"id": 22}], "size": size, "kill": True,
             "inProgress": False, "hasEcho": False}
    master = {"actors": [{"id": p, "subType": "Sage"} for p in roster],
              "abilities": [{"gameID": a, "name": f"Ability {a}"} for a in (60, 70, 80, 90)]}
    return observe({"code": "test", "startTime": 0, "masterData": master}, fight, raw)


def episodes(raw, size=3):
    return observation(raw, size)["radial_episodes"]


class RadialEvidenceTests(unittest.TestCase):
    def test_removal_keeps_hp_at_selection_and_measured_hp_for_each_linked_damage_target(self):
        packet = {"sourceID": 22, "packetID": 71, "abilityGameID": 80}

        def hp(value):
            return {"hitPoints": value, "maxHitPoints": 100}

        raw = [given(p) for p in (1, 2, 3)] + [
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            event(900, "applybuff", targetID=2, targetResources=hp(25)),
            {**ended(950, 1), "targetResources": hp(100)},
            event(950, "damage", sourceID=22, abilityGameID=60, targetID=1, amount=20, targetResources=hp(80)),
            event(1010, "cast", targetID=1, sourceResources={"x": 4, "y": 5}, **packet),
            event(1010, "applydebuff", targetID=1, sourceID=22, packetID=71, abilityGameID=90,
                  extraAbilityGameID=80, targetResources=hp(80)),
            event(1050, "heal", targetID=2, amount=10, targetResources=hp(35)),
            event(1100, "damage", targetID=1, amount=80, overkill=25, targetResources=hp(0), **packet),
            event(1100, "heal", targetID=2, amount=31, targetResources=hp(66)),
            event(1100, "damage", targetID=2, amount=20, targetResources=hp(46), **packet),
            event(1100, "damage", targetID=3, amount=20, **packet),
            event(1150, "heal", targetID=3, amount=10, targetResources=hp(90)),
            event(1200, "death", targetID=1, killerID=22, killingAbilityGameID=80),
            ended(2750, 2), ended(3420, 3)]
        pull = observation(raw)
        episode, = pull["radial_episodes"]
        anchor, = episode["anchors"]
        frames = {f["time_ms"]: f for f in map_frames(pull, episode, anchor, 250, 10, 3020)}
        first, partner, unknown = frames[550]["health_outcomes"]
        self.assertEqual((first["cast_event"], first["removal_event"], first["hit_event"], first["hit_ms"],
                          first["death_event"], first["death_ms"]), (8, 6, 11, 700, 16, 800))
        self.assertEqual([(first[k]["event"], first[k]["hp"]) for k in ("before", "pre_hit", "after")],
                         [(6, 100), (9, 80), (11, 0)])
        self.assertEqual([(partner[k]["event"], partner[k]["hp"]) for k in ("before", "pre_hit", "after")],
                         [(5, 25), (12, 66), (13, 46)])
        self.assertEqual(partner["after_conflict_events"], [12, 13])
        self.assertNotIn("death_event", partner)
        self.assertEqual(unknown["player"], 3)
        self.assertIsNone(unknown["before"])
        self.assertIsNone(unknown["pre_hit"])
        self.assertIsNone(unknown["after"])
        # A conflicting earlier timestamp is unknown at cast. On the receipt
        # frame the before reading is the pre-hit reading, not the cleanse HP.
        self.assertIsNone(frames[610]["health_outcomes"][0]["before"])
        self.assertEqual(frames[700]["health_outcomes"][0]["before"]["hp"], 80)
        self.assertFalse(frames[550]["zero_hp"])

    def test_map_cross_starts_on_measured_zero_freezes_there_and_preserves_death_time(self):
        def hp(at, kind, value, x=None, **extra):
            resources = {"hitPoints": value, "maxHitPoints": 100}
            if x is not None:
                resources.update(x=x, y=8)
            return event(at, kind, targetID=4, targetResources=resources, amount=42, **extra)

        raw = [given(p) for p in (1, 2, 3)] + [
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            hp(570, "calculateddamage", 0), hp(575, "damage", 0, simulated=True),
            hp(600, "damage", 0, 3), hp(610, "calculatedheal", 30, 8),
            hp(620, "applybuff", 0, 12), event(670, "death", targetID=4), ended(700, 1),
            event(750, "resurrect", targetID=4), hp(750, "applybuff", 10, 4),
            hp(780, "damage", 0), ended(800, 2), hp(850, "heal", 10, 9), ended(900, 3)]
        pull = observation(raw, 4)
        episode, = pull["radial_episodes"]
        anchor, = episode["anchors"]
        frames = {f["time_ms"]: f for f in map_frames(pull, episode, anchor, 250, 10, 500)}
        self.assertEqual(list(frames), [150, 200, 250, 300, 380, 400, 500])
        self.assertEqual([d["time_ms"] for d in pull["death_events"]], [270])
        self.assertEqual([(z["time_ms"], z["end_ms"]) for z in pull["map_zero_hp"]], [(200, 270), (380, 450)])
        self.assertFalse(frames[150]["dead_positions"])
        self.assertFalse(frames[150]["zero_hp"])
        for at in (200, 250, 300):
            marker, = frames[at]["dead_positions"]
            self.assertEqual((marker["position"], marker["event"]), ([3, 8], 7))
            self.assertFalse(any(s["player"] == 4 for s in frames[at]["players"] + frames[at]["next_positions"]))
            if at < 270:
                self.assertEqual(marker["zero_ms"], 200)
                self.assertNotIn("death_event", marker)
                self.assertEqual(frames[at]["health"][0]["hp"], 0)
            else:
                self.assertEqual(marker["death_ms"], 270)
        # A zero without a coordinate in the new life has a roster state only.
        self.assertEqual(frames[380]["zero_hp"], [{"player": 4, "time_ms": 380, "event": 14}])
        self.assertEqual(frames[380]["dead_positions"], [])
        self.assertFalse(frames[500]["zero_hp"])
        self.assertEqual(frames[500]["players"][0]["position"], [9, 8])

    def test_conflicting_zero_and_positive_resources_do_not_generate_a_cross(self):
        raw = [given(p) for p in (1, 2, 3)] + [
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            event(590, "damage", targetID=4, amount=20, targetResources={"hitPoints": 0, "maxHitPoints": 120}),
            event(590, "heal", targetID=4, amount=40, targetResources={"hitPoints": 40, "maxHitPoints": 120}),
            ended(700, 1), ended(800, 2), ended(900, 3)]
        pull = observation(raw, 4)
        self.assertEqual(pull["map_zero_hp"], [])
        conflict, = pull["map_health"]["4"]
        self.assertEqual({k: v for k, v in conflict.items() if k != "readings"}, {"time_ms": 190, "events": [5, 6]})
        self.assertEqual([(r["event"], r["hp"]) for r in conflict["readings"]], [(5, 0), (6, 40)])

    def test_frame_health_uses_dated_source_and_target_fractions_for_every_party_member(self):
        raw = [given(p) for p in (1, 2, 3)] + [
            event(540, "applybuff", sourceID=4, sourceResources={"hitPoints": 120, "maxHitPoints": 500},
                  targetID=1, targetResources={"hitPoints": 25, "maxHitPoints": 250}),
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            event(850, "calculateddamage", sourceID=4, sourceResources={"hitPoints": 90, "maxHitPoints": 450}),
            event(580, "heal", sourceID=1, targetID=4, amount=25, simulated=True,
                  targetResources={"hitPoints": 145, "maxHitPoints": 500}),
            event(650, "heal", sourceID=4, targetID=1, amount=50, tick=True,
                  targetResources={"hitPoints": 75, "maxHitPoints": 250}),
            ended(700, 1), ended(800, 2), ended(900, 3)]
        pull = observation(raw, 4)
        episode, = pull["radial_episodes"]
        anchor, = episode["anchors"]
        frames = {f["time_ms"]: f for f in map_frames(pull, episode, anchor, 200, 10, 500)}
        before = [{"player": 1, "hp": 25, "max_hp": 250, "event_type": "applybuff", "resource_side": "target",
                   "time_ms": 140, "event": 4},
                  {"player": 4, "hp": 120, "max_hp": 500, "event_type": "applybuff", "resource_side": "source",
                   "time_ms": 140, "event": 4}]
        self.assertEqual(frames[150]["health"], before)
        self.assertEqual(frames[150]["players"], [])
        self.assertEqual(frames[200]["health"], before)
        self.assertEqual(frames[300]["health"], [
            {"player": 1, "hp": 75, "max_hp": 250, "time_ms": 250, "event": 8,
             "event_type": "heal", "resource_side": "target"}, before[1]])
        self.assertEqual(frames[500]["health"][1], {"player": 4, "hp": 90, "max_hp": 450, "time_ms": 450,
                         "event": 6, "event_type": "calculateddamage", "resource_side": "source"})

    def test_unsupported_conflicting_and_previous_life_resources_cannot_supply_current_hp(self):
        def reading(at, **resources):
            return event(at, "applybuff", targetID=4, targetResources=resources)

        raw = [given(p) for p in (1, 2, 3)] + [
            reading(520, hitPoints=30, maxHitPoints=100),
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            reading(575, hitPoints=30, maxHitPoints=100), reading(575, hitPoints=40, maxHitPoints=100),
            reading(600, hitPoints=True, maxHitPoints=100), reading(610, hitPoints=10),
            reading(620, hitPoints=0, maxHitPoints=0), reading(630, hitPoints=11, maxHitPoints=10),
            reading(650, hitPoints=25, maxHitPoints=50), event(720, "death", targetID=4),
            reading(740, hitPoints=30, maxHitPoints=50), event(790, "resurrect", targetID=4),
            reading(790, hitPoints=30, maxHitPoints=50), reading(850, hitPoints=8, maxHitPoints=40),
            ended(700, 1), ended(800, 2), ended(900, 3)]
        pull = observation(raw, 4)
        episode, = pull["radial_episodes"]
        anchor, = episode["anchors"]
        frames = {f["time_ms"]: f for f in map_frames(pull, episode, anchor, 180, 10, 500)}
        self.assertEqual([p["hp"] for p in frames[150]["health"]], [30])
        self.assertEqual(frames[180]["health"], [])
        fallback, = frames[180]["health_last_known"]
        self.assertEqual((fallback["event"], fallback["time_ms"], fallback["hp"], fallback["max_hp"]), (4, 120, 30, 100))
        self.assertEqual((fallback["unavailable_events"], fallback["unavailable_ms"], fallback["conflicting_hp"]),
                         ([6, 7], 175, True))
        self.assertEqual([p["hp"] for p in frames[300]["health"]], [25])
        self.assertEqual(frames[400]["health"], [])
        self.assertEqual(frames[400]["health_last_known"], [])
        self.assertEqual([p["hp"] for p in frames[500]["health"]], [8])
        missing = [(r["time_ms"], r["events"]) for r in pull["map_health"]["4"] if "hp" not in r]
        self.assertEqual(missing, [(175, [6, 7]), (200, [8]), (210, [9]), (220, [10]), (230, [11]),
                                   (320, [13]), (390, [15, 16])])

    def test_last_known_hp_can_precede_the_window_and_never_uses_later_tied_events(self):
        def hp(at, event, value):
            point = {"time_ms": at, "event": event, "event_type": "heal", "resource_side": "target"}
            return {**point, "hp": value, "max_hp": 100} if value is not None else point

        readings = [hp(100, 1, 80), hp(200, 2, 60), hp(200, 3, 70), hp(300, 5, None),
                    hp(350, 7, None), hp(350, 9, 20)]
        track, _ = map_health_history({1: readings}, [(300, 400)], [], {})
        self.assertEqual([p["time_ms"] for p in track["1"]], [200, 300, 350])
        casts = {300: [{"event": 4, "name": "Flare", "hits": [{"player": 1, "time_ms": 350, "event": 8}]}]}
        outcome, = hit_health_outcomes({"map_health": track}, casts, [], {}, 300, 400)[300]
        self.assertIsNone(outcome["after"])
        self.assertIsNone(outcome["pre_hit"])
        previous = outcome["pre_hit_last_known"]
        self.assertEqual((previous["event"], previous["time_ms"], previous["hp"]), (1, 100, 80))
        self.assertEqual((previous["unavailable_ms"], previous["unavailable_events"]), (350, [7]))

        readings.insert(5, {"time_ms": 350, "event": 6, "event_type": "resurrect"})
        track, _ = map_health_history({1: readings}, [(300, 400)], [], {})
        outcome, = hit_health_outcomes({"map_health": track}, casts, [], {}, 300, 400)[300]
        self.assertIsNone(outcome["pre_hit"])
        self.assertNotIn("pre_hit_last_known", outcome)

    def test_inferred_return_requires_a_new_hp_reading_even_after_packets_from_a_dead_actor(self):
        raw = [given(p) for p in (1, 2, 3)] + [
            event(500, "applybuff", targetID=1, targetResources={"hitPoints": 20, "maxHitPoints": 40}),
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            event(680, "death", targetID=1),
            event(690, "death", targetID=4, sourceID=1, sourceResources={"hitPoints": 40, "maxHitPoints": 40}),
            event(770, "begincast", sourceID=1),
            event(850, "cast", sourceID=1, sourceResources={"hitPoints": 12, "maxHitPoints": 40}),
            ended(700, 2), ended(800, 3)]
        pull = observation(raw, 4)
        episode, = pull["radial_episodes"]
        anchor, = episode["anchors"]
        frames = {f["time_ms"]: f for f in map_frames(pull, episode, anchor, 200, 10, 400)}
        self.assertEqual([p["hp"] for p in frames[150]["health"]], [20])
        self.assertEqual(frames[300]["health"], [])
        self.assertEqual(frames[400]["health"], [])
        self.assertEqual([(r["time_ms"], r.get("hp")) for r in pull["map_health"]["1"]],
                         [(100, 20), (280, None), (450, 12)])

    def test_each_timer_comes_from_its_own_application_and_stops_at_its_first_interruption(self):
        raw = [given(1, duration=8200), given(2, duration=9999000), given(3, duration=2750.5),
               given(4, duration=12000), given(5, duration=5000), given(6, duration=5000),
               event(680, "dispel", sourceID=2, targetID=3, extraAbilityGameID=70, abilityGameID=33),
               event(710, "death", targetID=3),
               event(750, "refreshdebuff", targetID=4, sourceID=-1, abilityGameID=70, duration=29000),
               ended(800, 1), ended(850, 2), ended(870, 3),
               event(500, "refreshdebuff", targetID=6, sourceID=-1, abilityGameID=70, duration=7000)]
        ep, = episodes(raw, 6)
        self.assertEqual(ep["time_ms"], 100)
        self.assertEqual([(c["duration_ms"], c["timer_uncertain_ms"], c["timer_uncertain_event"], c["excluded"])
                          for c in ep["carriers"]], [
            (8200, None, None, None), (9999000, None, None, None),
            (2750.5, 280, 7, "life_boundary"), (12000, 350, 9, "status_changed"),
            (5000, 60_100, None, "censored"), (5000, 100, None, "ambiguous_application"),
        ])

    def test_missing_or_invalid_duration_never_supplies_a_timer_or_implies_expiry(self):
        for invalid in ({}, {"duration": 0}, {"duration": True}, {"duration": -1}, {"duration": "3000"},
                        {"duration": float("nan")}, {"duration": float("inf")}):
            with self.subTest(fields=invalid):
                ep, = episodes([given(1, **invalid), given(2), given(3), ended(700, 1)])
                self.assertIsNone(ep["carriers"][0]["duration_ms"])
                self.assertIsNone(ep["carriers"][0]["excluded"])

    def test_map_history_seeds_the_anchor_and_tracks_late_updates_independently_of_fitting(self):
        raw = [given(p) for p in (1, 2, 3)] + [
            event(480, "position", sourceID=1, sourceResources={"x": -8, "y": 1}),
            event(475, "position", sourceID=1, sourceResources={"x": -10, "y": 0}),
            event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 1, "y": 2}),
            ended(700, 1), ended(900, 2), ended(1200, 3),
            event(2100, "movement", sourceID=1, sourceResources={"x": 12, "y": 13}),
            event(2100, "movement", sourceID=1, sourceResources={"x": 15, "y": 14}),
            event(2280, "calculatedheal", targetID=1, targetResources={"x": 20, "y": 30}, tick=True),
            event(2300, "movement", sourceID=1, sourceResources={"x": 0, "y": 0}, simulated=True),
            event(15_000, "movement", sourceID=1, sourceResources={"x": 2, "y": 2}),
            event(2290, "cast", sourceID=22, targetID=1, targetResources={"x": 9, "y": 10}),
            event(2290, "movement", targetID=1, targetResources={"x": 9, "y": 10}),
        ]
        result = observation(raw)
        ep, = result["radial_episodes"]
        self.assertEqual(ep["carriers"][0]["positions"], [])
        self.assertEqual(result["map_positions"], {
            "1": [{"time_ms": 80, "event": 4, "position": [-8, 1],
                   "event_type": "position", "resource_side": "source", "tick": False},
                  {"time_ms": 1700, "events": [10, 11], "readings": [
                      {"event": 10, "position": [12, 13], "event_type": "movement", "resource_side": "source"},
                      {"event": 11, "position": [15, 14], "event_type": "movement", "resource_side": "source"}]},
                  {"time_ms": 1880, "event": 12, "position": [20, 30],
                   "event_type": "calculatedheal", "resource_side": "target", "tick": True},
                  {"time_ms": 1890, "event": 16, "position": [9, 10],
                   "event_type": "movement", "resource_side": "target", "tick": False}], "2": [], "3": [],
        })

    def test_cohort_preserves_movement_independent_of_damage_and_exact_packet_evidence(self):
        packet = {"sourceID": 22, "sourceInstance": 5, "packetID": 400}
        before = {"x": 21, "y": -3}
        after = {"x": 11.5, "y": -1}
        raw = [given(3), given(1), given(2),
               event(550, "cast", abilityGameID=60, sourceID=22, sourceResources={"x": 4, "y": 7}),
               event(800, "calculateddamage", targetID=22, sourceID=1, sourceResources=before),
               ended(950, 1),
               event(1050, "cast", abilityGameID=80, targetID=1, **packet),
               event(1050, "calculateddamage", targetID=1, abilityGameID=80, targetResources=after, **packet),
               event(1050, "applydebuff", targetID=1, abilityGameID=90, extraAbilityGameID=80, duration=300, **packet),
               event(1100, "damage", targetID=1, abilityGameID=80, amount=100, **packet),
               event(1250, "calculatedheal", targetID=2, sourceID=1, sourceResources=after),
               event(1170, "removedebuff", sourceID=22, sourceInstance=5, abilityGameID=90, targetID=1),
               ended(2750, 2), ended(3420, 3)]
        result = observation(raw)
        ep, = result["radial_episodes"]
        self.assertEqual((ep["time_ms"], ep["status"]), (100, 70))
        self.assertEqual(result["map_effect_intervals"], [{"player": 1, "ability": 90, "name": "Ability 90",
                         "time_ms": 650, "event": 9, "duration_ms": 300, "end_ms": 770, "end_event": 12}])
        anchor, = ep["anchors"]
        self.assertEqual((anchor["position"], anchor["event"], anchor["time_ms"]), ([4, 7], 4, 150))
        first = ep["carriers"][0]
        self.assertEqual((first["application_event"], first["removal_event"], first["removal_ms"]), (2, 6, 550))
        self.assertEqual([(r["time_ms"], r["event"], r["position"], r["independent"]) for r in first["positions"]],
                         [(400, 5, [21, -3], True), (650, 8, [11.5, -1], False), (850, 11, [11.5, -1], True)])
        self.assertTrue(first["positions"][1]["from_followup"])
        chain = first["followup"]
        self.assertEqual((chain["ability"], chain["event"], chain["hits"]),
                         (80, 7, [{"time_ms": 700, "player": 1, "event": 10, "amount": 100}]))
        effect, = chain["effects"]
        self.assertEqual((effect["ability"], effect["event"], effect["end_event"], effect["duration_ms"]),
                         (90, 9, 12, 300))
        self.assertIsNone(ep["carriers"][1]["followup"])

    def test_excludes_competing_removal_causes_and_keeps_censored_party_members(self):
        raw = [given(p) for p in range(1, 8)] + [given(8, duration=400)]
        raw += [ended(640, 1), event(640, "dispel", abilityGameID=123, extraAbilityGameID=70, sourceID=8, targetID=1),
                event(680, "death", targetID=2), ended(690, 2),
                event(750, "refreshdebuff", targetID=3, sourceID=-1, abilityGameID=70), ended(780, 3),
                ended(900, 4), ended(900, 4), ended(950, 5),
                event(541, "resurrect", targetID=6), ended(912, 8)]
        ep, = episodes(raw, 8)
        self.assertEqual([c["excluded"] for c in ep["carriers"]],
                         ["dispel", "life_boundary", "status_changed", "status_changed",
                          None, "life_boundary", "censored", "possible_expiry"])
        self.assertEqual(ep["carriers"][0]["exclusion_events"], [10])
        self.assertEqual(ep["carriers"][0]["removal_event"], 9)
        self.assertTrue(all(c["followup"] is None for c in ep["carriers"]))

    def test_simultaneous_conflicting_locations_and_unrelated_hostile_hits_cannot_verify_contact(self):
        def outgoing(at, x):
            return event(at, "cast", abilityGameID=62, sourceID=1, targetID=22,
                         sourceResources={"x": x, "y": 0})

        raw = [given(1), given(2), given(3), outgoing(600, 10), outgoing(600, 11),
               event(635, "damage", abilityGameID=63, targetID=1, sourceID=22,
                     amount=1, targetResources={"x": 12, "y": 1}),
               outgoing(650, 8), event(650, "damage", abilityGameID=63, targetID=1, sourceID=22,
                                       amount=1, targetResources={"x": 8, "y": 0}),
               ended(700, 1), ended(780, 2), ended(900, 3), event(760, "death", targetID=1),
               outgoing(800, 5)]
        ep, = episodes(raw)
        first = ep["carriers"][0]
        self.assertEqual(first["position_conflicts"], [{"time_ms": 200, "events": [4, 5]}])
        self.assertEqual([(p["event"], p["independent"]) for p in first["positions"]], [(6, False), (7, True)])
        self.assertIsNone(first["followup"])

    def test_different_status_sources_and_staggered_applications_do_not_form_a_cohort(self):
        self.assertEqual(episodes([given(1), given(2), {**given(3), "sourceID": 22}]), [])
        self.assertEqual(episodes([given(1), given(2), {**given(3), "timestamp": 501}]), [])

    def test_ambiguous_damage_packets_and_removal_positions_cannot_establish_a_crossing(self):
        location = {"x": 3, "y": 11}
        raw = [given(1), given(2), given(3), {**ended(800, 1), "targetResources": location}]
        for ability, at in ((81, 850), (82, 950)):
            packet = {"sourceID": 22, "targetID": 1, "packetID": ability}
            raw.extend([event(at, "cast", abilityGameID=ability, **packet),
                        event(at, "calculateddamage", abilityGameID=ability, targetResources=location, **packet),
                        event(at, "applydebuff", abilityGameID=90, extraAbilityGameID=ability, **packet),
                        event(at + 20, "damage", abilityGameID=ability, amount=15, **packet)])
        raw.extend([event(950, "cast", sourceID=1, targetID=1, abilityGameID=33, sourceResources=location),
                    ended(2000, 2), ended(3000, 3)])
        ep, = episodes(raw)
        first = ep["carriers"][0]
        self.assertIsNone(first["followup"])
        self.assertEqual([(p["event"], p["independent"]) for p in first["positions"]],
                         [(4, False), (6, False), (13, True)])
