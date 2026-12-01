import unittest

from raid_analysis.mechanics.radial_map import map_frames


def cast(at, event, source, instance, ability, position):
    return {"time_ms": at, "event": event, "source": source, "instance": instance,
            "ability": ability, "position": position}


def carrier(player, removal, event, at, position):
    return {"player": player, "removal_ms": removal, "removal_event": event, "excluded": None,
            "positions": [{"time_ms": at, "event": event - 1, "position": position}]}


class RadialMapTests(unittest.TestCase):
    def setUp(self):
        self.origin = cast(1000, 10, 8, None, 20, [10, 12])
        self.episode = {"status": 9, "time_ms": 700,
                        "carriers": [carrier(1, 1500, 32, 1480, [30, 12]),
                                     carrier(2, 2000, 52, 2075, [10, -10])]}
        self.subject = {"radial_episodes": [self.episode], "abilities": {"22": {"name": "Burst"}},
                        "resolved_casts": [self.origin, cast(1500, 30, 21, 1, 22, [11, 10]),
                                           cast(1500, 33, 21, 2, 22, [11, 14])]}

    def frames(self):
        rows = map_frames(self.subject, self.episode, self.origin, 1200, 50, 2000)
        return {row["time_ms"]: row for row in rows}

    def test_hit_preview_does_not_span_a_death_and_raise_or_claim_another_packets_death(self):
        wave = self.subject["resolved_casts"][1]
        wave.update(hits=[[1, 41], [2, 42]], hit_times_ms={"41": 1700, "42": 1700},
                    hit_amounts={"41": 20, "42": 30},
                    hit_coordinates={"41": {"position": [5, 7]}, "42": {"position": [6, 8]}})
        self.subject.update(map_deaths=[{"player": 1, "time_ms": 1550, "event": 35, "end_ms": 1600,
                                        "end_event": 39}],
                            death_events=[{"player": 2, "time_ms": 1750, "event": 47,
                                           "hit": {"event": 43, "amount": 25, "overkill": 4}}])
        rows = self.frames()
        survivor, = rows[1500]["health_outcomes"]
        self.assertEqual((survivor["player"], survivor["hit_event"]), (2, 42))
        self.assertNotIn("death_event", survivor)
        self.assertEqual([o["hit_event"] for o in rows[1700]["health_outcomes"]], [41, 42])

    def test_followup_without_coordinates_preserves_hp_until_each_recipients_impact(self):
        hits = [{"player": 1, "event": 40, "time_ms": 1600, "amount": 55},
                {"player": 2, "event": 42, "time_ms": 1620, "amount": 10}]
        self.episode["carriers"][0]["followup"] = {"time_ms": 1530, "event": 35, "name": "Flare", "hits": hits}
        self.subject["resolved_casts"].append(cast(1580, 38, 19, None, 21, [3, 5]))

        def hp(at, event, value):
            return {"time_ms": at, "event": event, "hp": value, "max_hp": 100,
                    "event_type": "damage", "resource_side": "target"}

        self.subject["map_health"] = {
            "1": [hp(1410, 26, 80), hp(1570, 37, 55), hp(1600, 40, 0)],
            "2": [hp(1420, 27, 90), hp(1620, 42, 80)]}
        frames = self.frames()
        for at, percentages in [(1500, [80, 90]), (1580, [55, 90]), (1600, [0, 90]), (1620, [0, 80])]:
            self.assertEqual([r["hp"] for r in frames[at]["health"]], percentages)
            self.assertEqual(frames[at]["damage_receipts"], [])
        self.assertEqual([(h["removal_event"], h["hit_event"], h["hit_ms"]) for h in frames[1500]["health_outcomes"]],
                         [(32, 40, 1600), (32, 42, 1620)])
        self.assertEqual(frames[1580]["health_outcomes"], [])
        for at, number in [(1600, 40), (1620, 42)]:
            impact, = frames[at]["health_outcomes"]
            self.assertEqual((impact["cast_event"], impact["hit_event"]), (35, number))
            self.assertEqual(impact["after"]["event"], number)
            self.assertNotIn("death_event", impact)

    def test_observed_points_have_individual_times_and_inferred_radius_stops_after_supported_losses(self):
        self.origin.update(hits=[[1, 23], [2, 24]], hit_amounts={"23": 50}, hit_times_ms={"23": 1175},
                           hit_coordinates={"23": {"position": [11, 12], "calculated": {
                               "event": 20, "time_ms": 1000, "position": [4, 8]}}})
        self.subject["resolved_casts"].extend([
            cast(2200, 55, 21, 3, 22, [12, 8]), cast(2200, 56, 21, 4, 22, [12, 16]),
            cast(2250, 57, 7, None, 42, [0, 0]), cast(12500, 90, 21, 5, 22, [2, 20]),
        ])
        rows = self.frames()
        self.assertEqual(rows[1000]["casts"][0]["hits"], [
            {"player": 1, "event": 23, "time_ms": 1175, "amount": 50, "position": [11, 12],
             "calculated": {"event": 20, "time_ms": 1000, "position": [4, 8]}},
            {"player": 2, "event": 24, "time_ms": None, "amount": None}])
        self.assertEqual(list(rows), [1000, 1175, 1200, 1500, 2000, 2200])
        self.assertEqual([frame["radius"] for frame in rows.values()], [None, None, 0, 15, 40, None])
        self.assertEqual(rows[1500]["players"], [{"player": 1, "event": 31, "time_ms": 1480, "position": [30, 12]}])
        self.assertEqual(rows[1000]["players"], [])
        self.assertEqual(rows[2000]["players"], rows[1500]["players"])
        self.assertEqual(rows[2200]["players"], [*rows[1500]["players"],
                         {"player": 2, "event": 51, "time_ms": 2075, "position": [10, -10]}])
        self.assertEqual(rows[1500]["removals"], [32])
        self.assertEqual([(c["source"], c["instance"], c["position"], c["event"], c["name"])
                          for c in rows[2200]["casts"]], [(21, 3, [12, 8], 55, "Burst"), (21, 4, [12, 16], 56, "Burst")])
        self.subject["radial_episodes"].append({"status": 9, "time_ms": 2150})
        self.assertNotIn(2200, self.frames())

    def test_receipt_frames_group_by_application_time_and_preserve_conflicting_measurements(self):
        wave_one, wave_two = self.subject["resolved_casts"][1:]
        wave_one.update(hits=[[1, 41], [2, 42]], hit_times_ms={"41": 1700, "42": 1700},
                        hit_coordinates={"41": {"position": [5, 7]}, "42": {"position": [11, 12],
                                         "calculated": {"time_ms": 1500, "event": 34, "position": [12, 14]}}})
        wave_two.update(hits=[[2, 43], [1, 45]], hit_times_ms={"43": 1700, "45": 2000},
                        hit_coordinates={"43": {"position": [12, 12]}, "45": {"position": [6, 8]}})
        self.subject["map_positions"] = {
            "1": [{"time_ms": 1700, "event": 41, "position": [5, 7], "event_type": "damage", "resource_side": "target"},
                  {"time_ms": 2000, "event": 45, "position": [6, 8]}],
            "2": [{"time_ms": 1500, "events": [34, 35]}, {"time_ms": 1700, "events": [42, 43]}]}
        frames = self.frames()
        self.assertEqual(list(frames), [1000, 1200, 1500, 1700, 2000])
        self.assertEqual(frames[1700]["casts"], [])
        self.assertEqual(frames[1700]["players"], [{"player": 1, "time_ms": 1700, "event": 41, "position": [5, 7],
                                                    "event_type": "damage", "resource_side": "target"}])
        self.assertEqual([(r["cast_time_ms"], r["cast_event"], r["instance"], r["event"], r["time_ms"], r["position"])
                          for r in frames[1700]["damage_receipts"]], [
                              (1500, 30, 1, 41, 1700, [5, 7]), (1500, 30, 1, 42, 1700, [11, 12]),
                              (1500, 33, 2, 43, 1700, [12, 12])])
        self.assertEqual([r.get("conflicting_position_events") for r in frames[1700]["damage_receipts"]],
                         [None, [42, 43], [42, 43]])
        hit = frames[1500]["casts"][0]["hits"][1]
        self.assertEqual(hit["conflicting_position_events"], [42, 43])
        self.assertEqual(hit["calculated"]["conflicting_position_events"], [34, 35])
        self.assertNotIn("conflicting_position_events", wave_one["hit_coordinates"]["42"]["calculated"])
        self.assertEqual(frames[1500]["damage_receipts"], [])
        self.assertEqual(frames[2000]["removals"], [52])
        self.assertEqual(frames[2000]["damage_receipts"][0]["event"], 45)

    def test_hit_frames_preserve_cast_identity_coordinate_evidence_and_occurrence_cutoffs(self):
        unrelated = cast(1100, 13, 19, None, 21, [3, 5])
        unrelated.update(hits=[[1, 14], [2, 15]], hit_times_ms={"14": 1150, "15": 1500},
                         hit_coordinates={"14": {"position": [4, 5]}, "15": {"position": [5, 6]}})
        self.subject["resolved_casts"].append(unrelated)
        self.origin.update(hits=[[1, 20], [1, 21], [2, 22]], hit_times_ms={"20": 1300, "21": 2100, "22": 12001},
                           hit_coordinates={"21": {"position": [1, 2]}, "22": {"position": [3, 5]}})
        frames = self.frames()
        self.assertEqual(list(frames), [1000, 1100, 1150, 1200, 1300, 1500, 2000, 2100])
        self.assertEqual([o["hit_event"] for o in frames[1000]["health_outcomes"]], [20, 21])
        self.assertEqual([o["hit_event"] for o in frames[1100]["health_outcomes"]], [14, 15])
        # A previous cast lands at the exact millisecond of the later removal.
        shared = frames[1500]
        self.assertEqual(shared["removals"], [32])
        previous, = shared["health_outcomes"]
        self.assertEqual((previous["cast_event"], previous["hit_event"], previous["hit_ms"]), (13, 15, 1500))
        self.assertNotIn("removal_event", previous)
        for at in (1150, 1300, 1500):
            self.assertEqual(frames[at]["damage_receipts"], [])
        self.assertEqual([o["hit_event"] for o in frames[1300]["health_outcomes"]], [20])
        self.assertIsNone(frames[1300]["health_outcomes"][0]["after"])
        self.subject["radial_episodes"].append({"status": 9, "time_ms": 2100})
        bounded = self.frames()
        self.assertEqual(list(bounded), [1000, 1100, 1150, 1200, 1300, 1500, 2000])
        self.assertEqual([o["hit_event"] for o in bounded[1000]["health_outcomes"]], [20])

    def test_unmapped_damage_and_death_keep_their_own_ability_and_source_events(self):
        self.subject["abilities"]["99"] = {"name": "Wound"}
        self.subject["death_events"] = [
            {"player": 1, "event": 40, "time_ms": 1600, "killing_name": "Wound",
             "hit": {"event": 34, "time_ms": 1525, "ability": "99", "amount": 90, "overkill": 10}},
            {"player": 2, "event": 45, "time_ms": 1700,
             "hit": {"event": 38, "time_ms": 1590, "ability": "99", "amount": 10}},
            {"player": 3, "event": 49, "time_ms": 1850, "killing_name": "Binding"},
            {"player": 4, "event": 50, "time_ms": 1920, "killing_name": "Venom", "killing_ability": 101,
             "hit": {"event": 39, "time_ms": 1580, "ability": "500", "amount": 20, "overkill": 2}},
        ]
        frames = self.frames()
        self.assertEqual(frames[1600]["deaths"], [
            {"player": 1, "event": 40, "time_ms": 1600, "killing_name": "Wound",
             "lethal_hit": {"event": 34, "time_ms": 1525, "name": "Wound"}}])
        self.assertEqual(frames[1700]["deaths"], [{"player": 2, "event": 45, "time_ms": 1700}])
        self.assertEqual(frames[1850]["deaths"], [
            {"player": 3, "event": 49, "time_ms": 1850, "killing_name": "Binding"}])
        self.assertEqual(frames[1920]["deaths"], [
            {"player": 4, "event": 50, "time_ms": 1920, "killing_name": "Venom",
             "lethal_hit": {"event": 39, "time_ms": 1580, "name": "Ability 500"}}])

    def test_only_confirmed_losses_date_the_lethal_cast_receipt_and_first_zero(self):
        wave_one, wave_two = self.subject["resolved_casts"][1:]
        wave_one.update(hits=[[1, 41], [2, 42]], hit_times_ms={"41": 1600, "42": 1600},
                        hit_coordinates={"41": {"position": [5, 7]}, "42": {"position": [4, 8]}})
        wave_two.update(hits=[[1, 44]], hit_times_ms={"44": 1620},
                        hit_coordinates={"44": {"position": [5, 7]}})
        self.subject["death_events"] = [
            {"player": 1, "time_ms": 1800, "event": 47, "hit": {"event": 41, "amount": 200}},
            {"player": 2, "time_ms": 1880, "event": 48, "hit": {"event": 42, "amount": 30}},
        ]
        self.subject["map_zero_hp"] = [
            {"kind": "zero_hp", "player": 1, "time_ms": 1600, "event": 41, "end_ms": 1800},
            {"kind": "zero_hp", "player": 2, "time_ms": 1660, "event": 45, "end_ms": 1710},
        ]
        frames = self.frames()
        self.assertEqual({at: f["deaths"] for at, f in frames.items() if f["deaths"]}, {
            1600: [{"player": 1, "time_ms": 1800, "event": 47, "zero_event": 41}],
            1880: [{"player": 2, "time_ms": 1880, "event": 48}]})
        self.assertNotIn(1800, frames)
        self.assertEqual([h.get("death_event") for c in frames[1500]["casts"] for h in c["hits"]], [47, None, None])
        self.assertEqual([r.get("death_event") for r in frames[1600]["damage_receipts"]], [47, None])
        self.assertEqual(frames[1660]["deaths"], [])
        self.subject["death_events"][1]["hit"]["overkill"] = 4
        self.assertEqual(self.frames()[1500]["casts"][0]["hits"][1]["death_event"], 48)

    def test_only_past_positions_are_carried_until_a_conflict_or_life_boundary(self):
        self.episode["carriers"].extend([
            {**carrier(3, 1600, 41, 1490, [5, 8]), "position_conflicts": [{"time_ms": 1505, "events": [34, 35]}]},
            carrier(4, 1600, 42, 1751, [17, 9]), carrier(5, 1600, 43, 1450, [14, 15]),
        ])
        self.subject["recoveries"] = [{"player": 5, "time_ms": 1488}]
        rows = self.frames()
        self.assertEqual([r["player"] for r in rows[1500]["players"]], [1, 3])
        self.assertEqual([r["player"] for r in rows[1600]["players"]], [1])
        self.assertEqual([r["player"] for r in rows[2000]["players"]], [1, 4])

    def test_position_ties_at_life_boundary_and_recovery_from_conflict(self):
        self.subject["map_positions"] = {
            "1": [{"time_ms": 900, "event": 7, "position": [8, 10]},
                  {"time_ms": 1200, "event": 16, "position": [9, 9]},
                  {"time_ms": 1470, "event": 21, "position": [14, 15]},
                  {"time_ms": 2000, "event": 60, "position": [21, 26]}],
            "2": [{"time_ms": 997, "event": 9, "position": [1, 2]},
                  {"time_ms": 1000, "events": [12, 13]},
                  {"time_ms": 1500, "event": 34, "position": [4, 5]}],
        }
        self.subject["death_events"] = [{"player": 1, "time_ms": 1200}]
        self.subject["recoveries"] = [{"player": 1, "time_ms": 1490}]
        rows = self.frames()
        self.assertEqual([(p["player"], p["event"]) for p in rows[1000]["players"]], [(1, 7)])
        self.assertEqual(rows[1200]["players"], [])
        self.assertEqual([(p["player"], p["event"]) for p in rows[1500]["players"]], [(2, 34)])
        self.assertEqual([(p["player"], p["event"]) for p in rows[2000]["players"]], [(1, 60), (2, 34)])

    def test_contradictory_cast_position_for_one_instance_preserves_other_instances(self):
        self.subject["resolved_casts"].append(cast(1500, 34, 21, 1, 23, [0, 0]))
        self.assertEqual([c["event"] for c in self.frames()[1500]["casts"]], [33])
        self.subject["resolved_casts"].append(cast(1000, 11, 8, None, 20, [15, 16]))
        self.assertEqual(self.frames(), {})

    def test_nonresolving_player_can_interpolate_at_a_cast_until_a_death_interrupts_the_bracket(self):
        self.subject["map_positions"] = {"2": [
            {"time_ms": 800, "event": 10, "position": [0, 10]},
            {"time_ms": 1300, "event": 11, "position": [5, 15]},
            {"time_ms": 1480, "event": 12, "position": [8, 20]},
        ]}
        self.assertEqual(self.frames()[1000]["next_positions"][0]["event"], 11)
        self.subject["map_deaths"] = [{"player": 2, "time_ms": 1100, "end_ms": 1480}]
        rows = self.frames()
        self.assertEqual(rows[1000]["next_positions"], [])
        self.assertNotIn(2, {p["player"] for p in rows[1200]["players"]})
        self.assertEqual(next(p for p in rows[1500]["players"] if p["player"] == 2)["event"], 12)

    def test_contact_bracket_never_crosses_a_life_boundary_or_coordinate_conflict(self):
        before = {"time_ms": 1480, "event": 31, "position": [30, 12],
                  "resource_side": "target", "event_type": "heal", "tick": True}
        after = {"time_ms": 1560, "event": 39, "position": [38, 12],
                 "resource_side": "source", "event_type": "cast", "tick": False}
        self.subject["map_positions"] = {"1": [before, after]}
        row = self.frames()[1500]
        self.assertEqual(row["next_positions"], [{"player": 1, **after}])
        self.assertEqual(row["players"], [{"player": 1, **before}])
        self.subject["death_events"] = [{"time_ms": 1560, "player": 1}]
        self.assertEqual(self.frames()[1500]["next_positions"], [])
        self.subject.pop("death_events")
        self.subject["map_positions"]["1"].insert(1, {"time_ms": 1540, "events": [35, 36]})
        self.assertEqual(self.frames()[1500]["next_positions"], [])

    def test_dead_noncarrier_has_one_fixed_cross_until_the_exclusive_return_time(self):
        before = {"time_ms": 900, "event": 8, "position": [1, 3]}
        self.subject.update(players=[1, 2, 3, 4], map_positions={
            "3": [before, {"time_ms": 1250, "event": 15, "position": [9, 9]},
                  {"time_ms": 1900, "event": 49, "position": [6, 2]}]})
        self.subject["map_deaths"] = [
            {"player": 3, "time_ms": 1150, "event": 13, "end_ms": 1900, "last_position": before},
            {"player": 4, "time_ms": 1100, "event": 12, "end_ms": None}]
        rows = self.frames()
        self.assertEqual(rows[1000]["dead_positions"], [])
        self.assertFalse(rows[1000]["next_positions"])
        for at in (1200, 1500):
            self.assertEqual(rows[at]["dead_positions"], [
                {"player": 3, "death_event": 13, "death_ms": 1150, **before}])
            self.assertFalse({3, 4} & {p["player"] for p in rows[at]["players"]})
        self.assertEqual(rows[2000]["dead_positions"], [])
        self.assertEqual(next(p["event"] for p in rows[2000]["players"] if p["player"] == 3), 49)

    def test_terminal_coordinate_can_end_an_earlier_bracket_and_never_starts_a_new_life(self):
        terminal = {"time_ms": 1300, "event": 20, "position": [15, 20]}
        self.subject.update(players=[1, 2, 3], map_positions={
            "3": [{"time_ms": 850, "event": 8, "position": [3, 5]}, terminal,
                  {"time_ms": 1350, "event": 21, "position": [7, 9]}]},
            map_zero_hp=[{"kind": "zero_hp", "player": 3, "time_ms": 1300, "event": 20,
                          "end_ms": 1450, "last_position": terminal}])
        rows = self.frames()
        self.assertIn({"player": 3, **terminal}, rows[1200]["next_positions"])
        self.assertEqual(rows[1300]["dead_positions"], [{"player": 3, **terminal, "zero_ms": 1300, "zero_event": 20}])
        self.assertFalse(any(s["player"] == 3 for s in rows[1500]["players"]))
