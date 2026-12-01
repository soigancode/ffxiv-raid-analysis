import unittest

from raid_analysis.engine import analyse, catalogue, learn, observe


def observation(
    events, *, report_code="sample", fight_id=2, start=1_000, duration=10_000,
    kill: bool | None = False, in_progress: bool | None = False, wipe_called=None, players=(1, 2), size=2,
    encounter_id=9, difficulty=7, has_echo: bool | None = False,
):
    report = {
        "code": report_code,
        "startTime": 10_000_000,
        "masterData": {"abilities": [{"gameID": 101, "name": "Pulse"}, {"gameID": 102, "name": "Echo"},
                                    {"gameID": 103, "name": "Pulse"}],
                       "actors": [{"id": 1, "subType": "Paladin"}, {"id": 2, "subType": "Warrior"},
                                  {"id": 3, "subType": "Scholar"}, {"id": 4, "subType": "Dancer"},
                                  {"id": 5, "subType": "Sage"}, {"id": 6, "subType": "Monk"},
                                  {"id": 70, "subType": "LimitBreak"}]},
    }
    fight = {
        "id": fight_id, "encounterID": encounter_id, "difficulty": difficulty, "hasEcho": has_echo,
        "startTime": start, "endTime": start + duration,
        "kill": kill, "inProgress": in_progress, "wipeCalledTime": wipe_called,
        "friendlyPlayers": players, "size": size, "enemyNPCs": [{"id": 99}],
    }
    return observe(report, fight, [
        {**event, "timestamp": start + event["timestamp"]} for event in events
    ])


def hit(player, time, overkill):
    return {"type": "damage", "timestamp": time, "sourceID": 99, "targetID": player,
            "abilityGameID": 101, "amount": 2_000, "overkill": overkill}


def death(player, time):
    return {"type": "death", "timestamp": time, "targetID": player}


def cast(time):
    return {"type": "cast", "timestamp": time, "sourceID": 99, "abilityGameID": 101}


class EncounterAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.loss = [hit(1, 9_400, 100), hit(2, 9_450, 500),
                     death(2, 9_600), death(1, 9_700)]

    def test_map_deaths_end_at_direct_life_evidence_even_without_a_resurrection_event(self):
        events = [death(1, 10), death(2, 20),
                  {**cast(30), "sourceID": 2, "sourceResources": {"hitPoints": 0}},
                  {**cast(40), "targetID": 1, "targetResources": {"hitPoints": 0}},
                  {**cast(50), "sourceID": 1, "sourceResources": {"hitPoints": 40}, "simulated": True},
                  {**hit(1, 60, 0), "targetResources": {"hitPoints": 40}},
                  {**cast(70), "targetID": 1, "targetResources": {"hitPoints": 43, "maxHitPoints": 100}},
                  {**cast(80), "sourceID": 2, "sourceResources": {"hitPoints": 51, "maxHitPoints": 100}},
                  death(2, 90), {"type": "resurrect", "targetID": 2, "timestamp": 120},
                  death(1, 105), {**cast(120), "type": "begincast", "sourceID": 1},
                  death(2, 160), {**death(1, 170), "simulated": True}]
        # The resurrection is received before an earlier death in the incoming sequence.
        result = analyse(observation(events), learn([]))
        self.assertEqual([(d["player"], d["time_ms"], d["event"], d["end_ms"], d["end_event"], d["end_reason"])
                          for d in result["map_deaths"]], [
            (1, 10, 1, 70, 7, "positive_hp"), (2, 20, 2, 80, 8, "positive_hp"),
            (2, 90, 9, 120, 10, "resurrection"), (1, 105, 11, 120, 12, "cast_started"),
            (2, 160, 13, None, None, None)])

    def test_conflicting_life_evidence_is_conservative_at_frame_boundaries(self):
        lost = death(1, 20)
        source = {"sourceID": 1, "sourceResources": {"hitPoints": 15}}
        conflicts = [lost, {**cast(20), **source}, {**cast(30), **source},
                     {**cast(30), "targetID": 1, "targetResources": {"hitPoints": 0}},
                     death(1, 40), death(1, 50), {"type": "resurrect", "timestamp": 50, "targetID": 1}]
        self.assertEqual([(d["time_ms"], d["end_ms"]) for d in observation(conflicts)["map_deaths"]],
                         [(20, 40), (40, 50)])

    def test_death_position_is_last_unambiguous_coordinate_in_that_life(self):
        def point(at, x, **extra):
            return {"type": "position", "sourceID": 1, "timestamp": at,
                    "sourceResources": {"x": x, "y": 2}, **extra}

        events = [point(5, 3), death(1, 10), point(13, -9),
                  {"type": "resurrect", "timestamp": 15, "targetID": 1},
                  point(15, 4), death(1, 20), point(27, 5), death(1, 30),
                  {**cast(33), "type": "begincast", "sourceID": 1}, point(34, 6), point(34, 9),
                  death(1, 40), point(42, -1), death(1, 45), point(45, 8)]
        deaths = observation(events)["map_deaths"]
        self.assertEqual([d.get("last_position") for d in deaths],
                         [{"time_ms": 5, "event": 1, "position": [3, 2], "event_type": "position",
                           "resource_side": "source", "tick": False},
                          None, None, None,
                          {"time_ms": 45, "event": 15, "position": [8, 2], "event_type": "position",
                           "resource_side": "source", "tick": False}])

    def test_whole_party_lethal_hits_explain_terminal_loss_without_assigning_fault(self):
        pull = observation(self.loss)
        result = analyse(pull, learn([pull]))
        self.assertEqual(result["outcome"], "wipe")
        self.assertEqual(result["deaths"], 2)
        self.assertIn("Pulse", result["terminal_event"])
        self.assertEqual(result["wipe_sequence"]["kind"], "party_loss")
        self.assertEqual(result["wipe_sequence"]["events"], [
            {"first_ms": 9_400, "last_ms": 9_700, "text": result["terminal_event"]},
        ])
        self.assertEqual(result["terminal_evidence"], [
            "sample/fight 2/event 2", "sample/fight 2/event 3",
            "sample/fight 2/event 1", "sample/fight 2/event 4",
        ])
        self.assertIsNone(result["root_cause"])
        self.assertIsNone(result["responsibility"])
        self.assertFalse(result["comparisons"])
        later_call = analyse(observation(self.loss, wipe_called=10_800), learn([]))
        self.assertTrue(later_call["wipe_called"])
        self.assertEqual(later_call["wipe_sequence"]["kind"], "wipe_call")
        self.assertEqual(later_call["terminal_event"], result["terminal_event"])
        self.assertEqual(later_call["wipe_sequence"]["events"], [
            *result["wipe_sequence"]["events"],
            {"first_ms": 9_800, "last_ms": 9_800, "text": "A wipe was explicitly called."},
        ])

    def test_clear_reset_missing_roster_and_ambiguous_losses(self):
        heal = {"type": "heal", "timestamp": 9_550, "targetID": 1, "amount": 200}
        recover = {"type": "resurrect", "timestamp": 9_800, "targetID": 2}
        later_action = {"type": "cast", "timestamp": 9_800, "sourceID": 1, "abilityGameID": 500}
        cases = [
            (self.loss, {"kill": True}, "clear", 2),
            (self.loss, {"in_progress": True}, "incomplete", 2),
            (self.loss, {"kill": None}, "unknown", 2),
            (self.loss, {"wipe_called": 10_000}, "wipe", 2),
            (self.loss, {"players": None}, "wipe", None),
            (self.loss, {"players": []}, "wipe", None),
            (self.loss, {"size": 8}, "wipe", 2),
            (self.loss, {"size": None}, "wipe", 2),
            (self.loss, {"players": (1, 2, 3)}, "wipe", 2),
            (self.loss, {"players": (1, 2, 77), "size": 3}, "wipe", 2),
            (self.loss, {"duration": 20_000}, "wipe", 2),
            ([hit(1, 9_400, 0)] + self.loss[1:], {}, "wipe", 2),
            (self.loss[:2] + [heal] + self.loss[2:], {}, "wipe", 2),
            (self.loss + [recover], {}, "wipe", 2),
            (self.loss + [later_action], {}, "wipe", 2),
        ]
        for events, options, outcome, deaths in cases:
            with self.subTest(options=options, events=events):
                result = analyse(observation(events, **options), learn([]))
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual(result["deaths"], deaths)
                self.assertIsNone(result["terminal_event"])
                self.assertIsNone(result["responsibility"])
                if "wipe_called" in options:
                    self.assertEqual(result["timeline"][0]["time_ms"], 9_000)
                    self.assertTrue(result["wipe_called"])
                else:
                    self.assertIsNone(result["wipe_sequence"])

    def test_closing_sequence_traces_distinct_waves_without_promoting_earlier_recovered_deaths(self):
        def deaths_to(ability, victims, at):
            rows = []
            for i, p in enumerate(victims):
                time = at + i * 100
                rows.extend([{**hit(p, time, 50), "abilityGameID": ability}, death(p, time + 100)])
            return rows

        events = [*deaths_to(103, (1, 2), 1_000),
                  *deaths_to(101, (1, 2), 39_000), *deaths_to(102, (3, 4), 47_000)]
        pull = observation(events, duration=50_000, players=(1, 2, 3, 4), size=4)
        result = analyse(pull, learn([]))
        finding = result["wipe_sequence"]
        self.assertEqual(finding["kind"], "linked_losses")
        self.assertEqual(finding["summary"], "Pulse killed 2. Echo killed 2.")
        self.assertIn("0:39.1–0:39.2", finding["text"])
        self.assertIn("0:47.1–0:47.2", finding["text"])
        self.assertIn("2 earlier recorded deaths", finding["text"])
        self.assertEqual(finding["events"], [
            {"first_ms": 39_100, "last_ms": 39_200, "text": "Pulse killed 2."},
            {"first_ms": 47_100, "last_ms": 47_200, "text": "Echo killed 2."},
        ])
        self.assertEqual(finding["context"], [
            "The pull had 2 earlier recorded deaths outside this sequence.",
            "Every listed player had a final recorded death, with no later cast or resurrection recorded for them.",
        ])
        self.assertIsNone(result["terminal_event"])
        self.assertIsNone(result["root_cause"])
        self.assertIsNone(result["responsibility"])
        self.assertEqual(finding["evidence"], [f"sample/fight 2/event {n}" for n in (2, 4, 5, 6, 7, 8, 9, 10, 11, 12)])

    def test_overlap_matches_exact_closing_deaths_across_lives_and_calls(self):
        def pair(at, packet):
            effects = [{"sourceID": 99, "targetID": player, "abilityGameID": 501} for player in (1, 2)]
            return [
                {**cast(at), "packetID": packet},
                *[{**effect, "timestamp": at, "type": "applydebuff", "extraAbilityGameID": 101,
                   "packetID": packet} for effect in effects],
                *[{**hit(p, at + 100, 0), "packetID": packet} for p in (1, 2)],
                {**cast(at + 500), "packetID": packet + 1},
                *[{**effect, "timestamp": at + 550, "type": "removedebuff"} for effect in effects],
                *[{**hit(p, at + 600, 100), "packetID": packet + 1} for p in (1, 2)],
                death(1, at + 700), death(2, at + 720),
            ]

        events = [*pair(1000, 40), *pair(9000, 50)]
        result = analyse(observation(events), learn([]))
        self.assertEqual(result["wipe_sequence"]["kind"], "party_loss")
        self.assertEqual(result["wipe_sequence"]["closing_deaths"], 2)
        self.assertEqual([(f["first_cast_event"], f["second_cast_event"], f["status_id"], f["closing"])
                          for f in result["overlaps"]], [(1, 6, 501, False), (13, 18, 501, True)])
        for case, pull in (("clear", observation(events, kill=True)),
                           ("wipe call", observation(events, wipe_called=10_000)),
                           ("incomplete roster", observation(events, size=4))):
            with self.subTest(case=case):
                findings = analyse(pull, learn([]))["overlaps"]
                self.assertEqual([f["closing"] for f in findings], [False, False])

    def test_distinct_ability_ids_and_separate_lives_cannot_supply_a_group_hit(self):
        different_ability = [self.loss[0], {**self.loss[1], "abilityGameID": 103}, *self.loss[2:]]
        late_repeated_death = [*self.loss, death(2, 9_900)]
        distant_group = [*self.loss, death(3, 50_000), death(4, 50_100)]
        for events, options in [
            (different_ability, {}),
            (late_repeated_death, {}),
            (distant_group, {"duration": 52_000, "players": (1, 2, 3, 4), "size": 4}),
        ]:
            with self.subTest(events=events):
                result = analyse(observation(events, **options), learn([]))
                self.assertIsNone(result["wipe_sequence"])
        mixed = [*self.loss, {**hit(3, 9_800, 50), "abilityGameID": 103}, death(3, 9_900)]
        result = analyse(observation(mixed, players=(1, 2, 3), size=3), learn([]))
        self.assertIn("Pulse (ID 101) killed 2", result["summary"])
        self.assertIn("Pulse (ID 103) killed 1", result["wipe_sequence"]["text"])

    def test_intervening_cast_ambiguous_lethal_hit_or_disagreeing_instance_limits_evidence(self):
        events = [
            [hit(1, 9_100, 70), hit(1, 9_200, 0), *self.loss],
            [*self.loss, {"type": "cast", "timestamp": 9_550, "sourceID": 1, "abilityGameID": 201}],
        ]
        for rows in events:
            with self.subTest(rows=rows):
                result = analyse(observation(rows), learn([]))
                self.assertIsNone(result["wipe_sequence"])
        separate_sources = [*self.loss[:2], {**self.loss[2], "killerInstance": 2},
                            {**self.loss[3], "killerInstance": 3}]
        result = analyse(observation(separate_sources), learn([]))
        self.assertIsNone(result["terminal_event"])
        self.assertEqual(result["wipe_sequence"]["kind"], "linked_losses")

    def test_uncredited_closing_deaths_and_zero_deaths_have_distinct_explanations(self):
        self.assertIn("No player deaths recorded", analyse(observation([]), learn([]))["summary"])
        result = analyse(observation([death(1, 9_000), death(2, 9_200)]), learn([]))
        self.assertIn("No killing ability recorded for the 2 closing deaths", result["summary"])
        self.assertIsNone(result["wipe_sequence"])

    def test_called_wipe_preserves_preceding_losses_and_excludes_post_call_cleanup(self):
        events = [hit(1, 4_000, 100), hit(2, 4_100, 50), death(1, 4_200), death(2, 4_300),
                  {**hit(3, 8_000, 40), "abilityGameID": 102}, {**hit(4, 8_000, 35), "abilityGameID": 102},
                  death(3, 8_100), death(4, 8_200)]
        options = {"players": (1, 2, 3, 4), "size": 4, "wipe_called": 8_500}
        sequence = analyse(observation(events, **options), learn([]))["wipe_sequence"]
        self.assertEqual(sequence["kind"], "wipe_call")
        self.assertIn("Pulse killed 2", sequence["text"])
        self.assertNotIn("Echo", sequence["text"])
        self.assertEqual(sequence["events"], [
            {"first_ms": 4_200, "last_ms": 4_300, "text": "Pulse killed 2."},
            {"first_ms": 7_500, "last_ms": 7_500, "text": "A wipe was explicitly called."},
        ])
        self.assertEqual(sequence["context"], [])
        self.assertEqual(len(sequence["evidence"]), 5)
        prior_raise = {"type": "resurrect", "timestamp": 6_000, "targetID": 2}
        after_raise = analyse(observation([*events, prior_raise], **options), learn([]))["wipe_sequence"]
        self.assertEqual(after_raise["evidence"], ["sample/fight 2/wipeCalledTime"])

    def test_compact_summary_prefers_corroborated_groups_over_an_earlier_death_credit(self):
        events = [
            {**death(1, 200), "killerID": 99, "killingAbilityGameID": 300},
            {**death(2, 400), "killerID": 99, "killingAbilityGameID": 300},
            hit(3, 4_000, 50), hit(4, 4_100, 40), death(3, 4_200), death(4, 4_200),
            {**hit(5, 8_000, 10), "abilityGameID": 102}, {**hit(6, 8_000, 10), "abilityGameID": 102},
            death(5, 8_200), death(6, 8_200),
        ]
        sequence = analyse(observation(events, players=(1, 2, 3, 4, 5, 6), size=6), learn([]))["wipe_sequence"]
        self.assertEqual(sequence["summary"], "Pulse killed 2. Echo killed 2. Further losses in detail.")
        self.assertIn("FF Logs credits Ability 300 for 2 deaths", sequence["text"])

    def test_other_pulls_define_observed_timing_and_clear_counterevidence(self):
        subject = observation([cast(4_500), *self.loss])
        other_upload = observation([cast(4_200)], report_code="duplicate")
        clear = observation([cast(5_000), hit(1, 7_000, 0)], start=20_000, fight_id=3, kill=True)
        short = observation([cast(3_500)], start=50_000, fight_id=4, in_progress=True)
        pulls = [subject, other_upload, clear, short, short]
        knowledge = learn(pulls)
        self.assertEqual(knowledge, learn(reversed(pulls)))
        self.assertEqual(knowledge["pull_count"], 3)
        self.assertEqual(knowledge["abilities"]["101"]["first_cast_range_ms"], [3_500, 5_000])
        self.assertEqual(knowledge["abilities"]["101"]["pull_count"], 3)
        comparisons = analyse(subject, knowledge)["comparisons"]
        self.assertEqual(len(comparisons), 2)
        self.assertIn("1 other recorded clear", comparisons[0]["text"])
        self.assertIn("2 other pulls", comparisons[1]["text"])
        self.assertIn("3.5s to 5.0s", comparisons[1]["text"])
        self.assertNotIn("duplicate", str(comparisons))
        self.assertEqual(analyse(subject, learn([clear, short]))["comparisons"], comparisons)

    def test_death_context_uses_recorded_healing_and_only_supplied_hit_resources(self):
        heal = {"type": "heal", "timestamp": 8_000, "targetID": 1, "amount": 450, "overheal": 50}
        damage = {**hit(1, 9_400, 100), "absorbed": 75, "mitigated": 225,
                  "targetResources": {"hitPoints": 0, "maxHitPoints": 3_000}}
        pull = observation([heal, damage, hit(2, 9_500, None), death(1, 9_600), death(2, 9_700)])
        first, second = analyse(pull, learn([]))["timeline"]
        self.assertIn("restored 450 HP 1600 ms before death", first["text"])
        self.assertIn("75 shield absorption", first["text"])
        self.assertIn("225 mitigated damage", first["text"])
        self.assertIn("sample was 0/3,000 HP", first["text"])
        self.assertEqual(first["evidence"], [
            "sample/fight 2/event 1", "sample/fight 2/event 2", "sample/fight 2/event 4",
        ])
        self.assertNotIn("HP", second["text"])
        self.assertNotIn("overkill", second["text"])
        self.assertNotIn("mitigated", second["text"])

    def test_killing_ability_remains_observed_even_when_a_damage_pair_is_ambiguous(self):
        attribution = {**death(1, 9_800), "killerID": 99, "killingAbilityGameID": 101}
        matches = observation([hit(1, 7_200, 400), attribution])
        direct = analyse(matches, learn([]))
        self.assertIn("Pulse recorded for 1 death", direct["summary"])
        self.assertIn("2600 ms before death", direct["timeline"][0]["text"])
        self.assertIsNone(direct["root_cause"])
        cases = [
            [hit(1, 7_200, 400), {**attribution, "killerID": 98}],
            [hit(1, 7_200, 400), {**attribution, "killingAbilityGameID": 102}],
            [hit(1, 7_200, 400), hit(1, 7_400, 300), attribution],
            [hit(1, 7_200, 400), {**hit(1, 8_000, 700), "sourceID": 80}, attribution],
            [{**hit(1, 7_200, 400), "simulated": True}, attribution],
            [hit(1, 7_200, 400), {"type": "heal", "timestamp": 8_000, "targetID": 1, "amount": 40}, attribution],
        ]
        for events in cases:
            with self.subTest(events=events):
                obs = observation(events)
                self.assertIsNone(obs["death_events"][0]["hit"])
                self.assertIsNotNone(obs["death_events"][0]["killing_name"])

    def test_preceding_hit_has_separately_sourced_cast_and_damage_health_samples(self):
        context = {"sourceID": 99, "targetID": 1, "sourceInstance": 2, "abilityGameID": 102, "packetID": 8}
        prior_cast = {**context, "type": "cast", "timestamp": 4000,
                      "targetResources": {"hitPoints": 3000, "maxHitPoints": 3000}}
        prior_hit = {**context, "type": "damage", "timestamp": 4300, "amount": 1000,
                     "targetResources": {"hitPoints": 2000, "maxHitPoints": 3000}}
        final = hit(1, 6300, 75)
        rows = [prior_hit, prior_cast, final, death(1, 6500)]
        obs = observation(rows)
        finding = analyse(obs, learn([]))["timeline"][-1]
        self.assertIn("Echo recorded 1,000 damage 2.000s before Pulse", finding["text"])
        self.assertIn("Echo cast sampled 3,000/3,000 HP", finding["text"])
        self.assertIn("Echo damage packet sampled 2,000/3,000 HP", finding["text"])
        self.assertIn("2,000 damage 200 ms before death with 75 overkill", finding["text"])
        self.assertEqual(finding["evidence"], [f"sample/fight 2/event {i}" for i in (1, 2, 3, 4)])
        for changes in ({"packetID": 7}, {"targetID": 2}, {"sourceInstance": 3}, {"simulated": True}):
            with self.subTest(changes=changes):
                obs = observation([prior_hit, {**prior_cast, **changes}, final, death(1, 6500)])
                finding = analyse(obs, learn([]))["timeline"][-1]
                self.assertIn("Echo recorded 1,000 damage", finding["text"])
                self.assertNotIn("cast sampled", finding["text"])
                self.assertNotIn("sample/fight 2/event 2", finding["evidence"])

    def test_preceding_hit_requires_a_recent_positive_hit_in_the_same_damage_sequence(self):
        prior = {**hit(1, 5000, None), "abilityGameID": 102}
        final = hit(1, 7000, 300)
        for earlier in (
            [{**prior, "timestamp": 1000}], [{**prior, "timestamp": 7000}],
            [{**prior, "targetID": 2}], [{**prior, "simulated": True}], [{**prior, "amount": 0}],
            [prior, {"type": "heal", "timestamp": 6000, "targetID": 1, "amount": 1}],
            [prior, death(1, 6000)], [prior, {"type": "resurrect", "timestamp": 6000, "targetID": 1}],
        ):
            with self.subTest(earlier=earlier):
                obs = observation([*earlier, final, death(1, 7050)])
                last = obs["death_events"][-1]["hit"]
                self.assertEqual(last["overkill"], 300)
                self.assertNotIn("preceding_hit", last)

    def test_chronological_pairing_preserves_raw_numbers_and_excludes_limit_break_actors(self):
        with self.assertRaisesRegex(ValueError, "Conflicting observations"):
            learn([observation([]), observation([cast(100)])])
        obs = observation([cast(100), death(70, 9_000), death(1, 9_700),
                           hit(1, 9_400, 400), cast(10), cast(10)], players=(1, 2, 70))
        self.assertEqual(obs["players"], [1, 2])
        self.assertEqual(obs["abilities"]["101"]["cast"], {"time_ms": 10, "event": 5})
        self.assertEqual(len(obs["death_events"]), 1)
        self.assertEqual(obs["death_events"][0]["hit"]["event"], 4)
        self.assertEqual(obs["death_events"][0]["event"], 3)

    def test_catalogue_preserves_one_trace_per_report_in_selected_encounter_and_difficulty(self):
        first = observation([cast(3_000)])
        second = observation([hit(1, 4_000, 0)], report_code="another")
        later = observation([cast(5_000)], fight_id=9)
        other_mode = observation([cast(1_000)], report_code="elsewhere", difficulty=8)
        other_fight = observation([cast(1_000)], report_code="unrelated", encounter_id=10)
        with_echo = observation([cast(1_000)], report_code="echo", has_echo=True)
        unknown_echo = observation([cast(1_000)], report_code="unknown", has_echo=None)
        pulls = [later, first, first, second, other_mode, other_fight, with_echo, unknown_echo]
        reports = catalogue(pulls, 9, 7, has_echo=False)["101"]["reports"]
        self.assertEqual(set(reports), {"sample", "another"})
        self.assertEqual(reports["sample"]["evidence"], "sample/fight 2/event 1")
        self.assertEqual(reports["another"]["kind"], "damage")


if __name__ == "__main__":
    unittest.main()
