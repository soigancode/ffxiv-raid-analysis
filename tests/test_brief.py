import unittest

from raid_analysis.reporting.brief import BriefEvent, pull_brief


def overlap(first_event, second_event, first_ms, second_ms, players, carrier, *, closing=True):
    return {"closing": closing, "ability": 55, "name": "Pulse", "status_id": 17, "status": "Exposure",
            "first_cast_event": first_event, "second_cast_event": second_event,
            "first_ms": first_ms, "second_ms": second_ms, "players": players, "first_carrier": players[0],
            "second_carrier": carrier, "carrier_status": "Countdown",
            "clears": [{"gap_ms": 2600, "pull": 4}]}


class PullBriefTests(unittest.TestCase):
    def setUp(self):
        labels = {1: "Amber Lake", 2: "Brook Hill", 3: "Cloud Vale", 4: "Dawn Fen"}
        self.result = {
            "outcome": "wipe", "summary": "Wipe. Pulse killed 5.", "player_names": labels,
            "wipe_sequence": {"kind": "linked_losses", "closing_deaths": 8},
            "overlaps": [
                overlap(10, 13, 500, 650, [1], 7, closing=False),
                overlap(28, 32, 15200, 15500, [3, 4], 4),
                overlap(16, 22, 14000, 14200, [1, 2], 2),
            ],
        }

    def test_missed_tower_names_the_recurring_soaker_without_assigning_fault(self):
        attack = {
            "source": 10, "name": "Surge", "event": 27, "time_ms": 8500, "hit_players": 4,
            "direct_deaths": 3, "missed_target": True, "possible_soak": True, "missed_tower_soak": True,
            "preceding": {"name": "Spark", "time_ms": 8000, "event": 25, "relative_to_companion": "south",
                          "companions": [{}], "comparisons": {"no_player": {"casts": 2, "followed": 2},
                                                               "player": {"casts": 6, "followed": 0}}},
            "usual_soaker": {"wave": 2, "position": "outer", "player": 1, "support": 3, "observed": 3,
                             "unresolved": 0, "availability": "alive"},
            "other_losses": [], "status_losses": [],
        }
        self.result.update(overlaps=[], wipe_sequence={"kind": "linked_losses", "closing_deaths": 3,
                                                       "closing_attack": attack})
        headline, events = pull_brief(self.result)
        self.assertEqual(headline, "Missed tower soak (Spark south, usually Amber) · Surge killed 3")
        self.assertEqual(events[0].text, "Wave 2 outer tower missed. Amber soaked it on 3/3 comparable pulls.")
        self.assertEqual((events[0].time_ms, events[0].cast_event), (8000, 25))
        attack["usual_soaker"].update(availability="dead", unresolved=1)
        self.assertIn("3/3 other pulls with a confirmed soak. Amber was already dead.", pull_brief(self.result)[1][0].text)
        attack["usual_soaker"]["player"] = None
        self.assertEqual(pull_brief(self.result)[0], "Missed tower soak (Spark south) · Surge killed 3")

    def test_rows_name_associated_carriers_and_distinguish_victims_from_fault(self):
        self.result["overlaps"][2]["carrier_removals"] = [
            {"player": 1, "time_ms": 13900, "active_effect": None, "dispel": None},
            {"player": 2, "time_ms": 14150, "event": 21, "active_effect": {"time_ms": 14000, "name": "Exposure",
             "duration_ms": 1760, "end_ms": 14205}, "dispel": None},
        ]
        self.result["overlaps"][1]["carrier_removals"] = [
            {"player": 3, "time_ms": 15100, "active_effect": None, "dispel": None},
            {"player": 4, "time_ms": 15400, "active_effect": {"time_ms": 15200, "name": "Exposure",
             "duration_ms": 1713, "end_ms": 15520}, "dispel": None},
        ]
        headline, lines = pull_brief(self.result)
        self.assertEqual(headline, "Brook & Dawn’s debuffs ended too early · Pulse overlap killed 4")
        self.assertEqual(lines, [
            BriefEvent(14150, "Brook’s debuff ended with 1.61 s of Exposure left.", 21),
            BriefEvent(15400, "Dawn’s debuff ended with 1.51 s of Exposure left."),
        ])
        self.result["overlaps"][1]["carrier_removals"][1]["active_effect"] = None
        headline, lines = pull_brief(self.result)
        self.assertEqual(headline, "Brook & Dawn’s debuffs ended second · Pulse overlap killed 4")
        self.assertEqual(lines[-1], BriefEvent(15400, "Dawn’s debuff ended."))

    def test_a_measured_timer_alone_does_not_establish_safer_spacing(self):
        hit = self.result["overlaps"][2]
        hit["carrier_removals"] = [
            {"player": 1, "time_ms": 13900, "active_effect": None},
            {"player": 2, "time_ms": 14150,
             "active_effect": {"name": "Exposure", "time_ms": 14000, "duration_ms": 151}},
        ]
        self.result["overlaps"] = [hit]
        self.result["wipe_sequence"]["closing_deaths"] = 2
        for controls in ([], [{"gap_ms": 200, "pull": 4}]):
            with self.subTest(controls=controls):
                hit["clears"] = controls
                headline, lines = pull_brief(self.result)
                self.assertEqual(headline, "Brook’s debuff ended second · Pulse overlap killed 2")
                self.assertEqual(lines, [BriefEvent(14150, "Brook’s debuff ended with <0.01 s of Exposure left.")])

    def test_missing_expired_or_disputed_timers_keep_the_observed_effect(self):
        hit = self.result["overlaps"][2]
        carrier = {"player": 2, "time_ms": 14150}
        effect = {"name": "Exposure", "time_ms": 14000}

        def removals(duration):
            return [{"player": 1, "time_ms": 13900, "active_effect": None},
                    {**carrier, "active_effect": {**effect, "duration_ms": duration}}]

        self.result["wipe_sequence"]["closing_deaths"] = 2
        for durations in [(None,), (150,), (140,), (None, 1700), (1700, 1900)]:
            with self.subTest(durations=durations):
                self.result["overlaps"] = [{**hit, "carrier_removals": removals(ms)} for ms in durations]
                self.assertEqual(pull_brief(self.result)[1], [BriefEvent(14150, "Brook’s debuff ended during Exposure.")])

    def test_alternative_status_or_recovered_hit_cannot_inflate_a_minor_overlap(self):
        early, _, closing = self.result["overlaps"]
        self.result["overlaps"] = [early, closing, {**closing, "status_id": 87}]
        self.assertEqual(pull_brief(self.result)[0], "Wipe trigger unknown · Pulse killed 5")
        self.result["overlaps"].append({**closing, "second_cast_event": 47, "players": [3, 4], "ability": 56})
        self.assertEqual(pull_brief(self.result)[0], "Wipe trigger unknown · Pulse killed 5")
        self.result["wipe_sequence"]["closing_deaths"] = 4
        self.assertEqual(pull_brief(self.result), ("Wipe trigger unknown · Pulse killed 5", []))

    def test_missing_carrier_or_comparison_keeps_only_observed_losses(self):
        hit = {**self.result["overlaps"][1], "second_carrier": None, "clears": []}
        self.result["overlaps"] = [hit]
        self.result["wipe_sequence"]["closing_deaths"] = 3
        self.result["player_names"] = {}
        headline, lines = pull_brief(self.result)
        self.assertEqual(headline, "Second carrier unclear · Pulse overlap killed 2")
        self.assertEqual(lines, [BriefEvent(15500, "Repeat Pulse on Player 3 & Player 4 during Exposure.", cast_event=32)])

    def test_one_unidentified_cast_keeps_partial_carrier_names_out_of_the_headline(self):
        del self.result["overlaps"][1]["second_carrier"]
        headline, _ = pull_brief(self.result)
        self.assertEqual(headline, "Second carriers unclear · Pulse overlap killed 4")

    def test_ambiguous_holders_for_one_cast_share_one_row_without_attribution(self):
        _, hit, _ = self.result["overlaps"]
        self.result["overlaps"] = [hit, {**hit, "second_carrier": 1, "players": [2, 3]}]
        self.result["wipe_sequence"]["closing_deaths"] = 6
        self.assertEqual(pull_brief(self.result), (
            "Second carrier unclear · Pulse overlap killed 3",
            [BriefEvent(15500, "Repeat Pulse on Cloud, Dawn & Brook during Exposure.", cast_event=32)],
        ))

    def test_callout_names_distinguish_every_member_of_the_roster(self):
        self.result["player_names"].update({5: "Brook Vale", 6: "Dawn Fen"})
        headline, _ = pull_brief(self.result)
        self.assertEqual(headline, "Brook Hill & Dawn Fen (actor 4)’s debuffs ended second · Pulse overlap killed 4")
        self.result["player_names"][2] = "Player 2"
        self.assertIn("Player 2 & Dawn Fen (actor 4)", pull_brief(self.result)[0])

    def test_explicit_call_confirmed_responsibility_and_other_outcomes_take_priority(self):
        called = {**self.result, "wipe_sequence": {"kind": "wipe_call", "summary": "Called at 0:12.0."},
                  "timeline": [{"kind": "wipe_call", "time_ms": 12019}]}
        self.assertEqual(pull_brief(called), ("Wipe called", [BriefEvent(12019, "Wipe called.")]))
        known = {**self.result, "root_cause": "Observed cause.", "responsibility": "Confirmed party fault."}
        self.assertEqual(pull_brief(known), ("Observed cause. · Confirmed party fault.", []))
        self.assertEqual(pull_brief({"outcome": "clear", "summary": "Clear."}), ("", []))
        unresolved = {"outcome": "wipe", "summary": "Wipe. No player deaths recorded."}
        self.assertEqual(pull_brief(unresolved), ("No player deaths recorded.", []))
