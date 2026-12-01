import unittest

from raid_analysis.mechanics.overlap import overlap_findings


def packet(number, at, recipients, *, carrier, expiry=None, lethal=False):
    return {
        "event": number, "time_ms": at, "packet_id": number + 1000, "source": 90,
        "ability": 31, "name": "Pulse", "cast_target": recipients[0] if len(recipients) == 1 else -1,
        "hits": [{"player": p, "event": number + p, "time_ms": at + 50,
                  "hp": 0 if lethal else 100, "overkill": 10 if lethal else None} for p in recipients],
        "applied": [{"player": p, "ability": 41, "name": "Frailty", "time_ms": at, "event": number + 5 + p,
                     "end_ms": expiry, "end_event": number + 700 + p if expiry is not None else None,
                     "duration_ms": 1500} for p in recipients],
        "prior_removals": [{"player": carrier, "ability": 51, "name": "Mark",
                            "time_ms": at - 80, "event": number - 1}],
    }


def pull(number, *, wipe=False):
    at = 30_000
    interval = 700 if wipe else 2400
    first = packet(30, at, [1, 2], carrier=1, expiry=at + (interval if wipe else 1500))
    second = packet(50, at + interval, [1, 2], carrier=2, lethal=wipe)
    deaths = [{"player": p, "event": 100 + p, "time_ms": at + interval + 600,
               "hit": {"event": 50 + p, "overkill": 10}} for p in (1, 2)] if wipe else []
    return {"report_code": "sample", "fight_id": number, "start_epoch_ms": number * 100_000,
            "outcome": "wipe" if wipe else "clear", "difficulty": 3, "has_echo": False,
            "encounter_id": 27, "party_size": 2, "players": [1, 2],
            "attack_packets": [first, second, packet(80, 46_000, [2], carrier=2)],
            "death_events": deaths, "recoveries": []}


class OverlapTests(unittest.TestCase):
    def test_same_players_survive_a_wider_gap_and_independent_casts_support_carrier_association(self):
        subject, early, late = pull(1, wipe=True), pull(2), pull(3)
        first_hit, second_hit = subject["attack_packets"][1]["hits"]
        first_hit.update(amount=160, max_hp=160, snapshot_amount=170, snapshot_event=301)
        second_hit.update(amount=140, max_hp=180, snapshot_amount=900, snapshot_event=302)
        match, = overlap_findings(subject, [subject, late, early, late])
        self.assertEqual(match["lethal_damage"], [{"player": 1, "amount": 170, "max_hp": 160}])
        self.assertIn("sample/fight 1/event 301", match["evidence"])
        self.assertNotIn("sample/fight 1/event 302", match["evidence"])
        self.assertEqual(match["players"], [1, 2])
        self.assertEqual((match["name"], match["status"], match["duration_ms"]), ("Pulse", "Frailty", 1500))
        self.assertEqual(match["second_ms"] - match["first_ms"], 700)
        self.assertEqual((match["first_carrier"], match["second_carrier"], match["carrier_status"]),
                         (1, 2, "Mark"))
        self.assertEqual([(c["pull"], c["gap_ms"]) for c in match["clears"]], [(2, 2400), (3, 2400)])
        self.assertIn("sample/fight 1/event 101", match["evidence"])
        self.assertEqual(len(match["evidence"]), len(set(match["evidence"])))
        self.assertIn("sample/fight 3/event 79", match["evidence"])
        self.assertIn("sample/fight 2/event 51", match["clears"][0]["evidence"])

    def test_carrier_timing_and_dispel_evidence_even_when_the_carrier_survived(self):
        subject = pull(1, wipe=True)
        subject["death_events"].pop()
        first, second = subject["attack_packets"][:2]
        first["applied"][1]["duration_ms"] = 1800
        second["prior_removals"][0]["dispel"] = {"ability": 91, "name": "Dispel", "time_ms": 30620,
                                                 "event": 48, "source": 1}
        match, = overlap_findings(subject, [pull(2), pull(3)])
        earlier, later = match["carrier_removals"]
        self.assertEqual(earlier, {"player": 1, "ability": 51, "name": "Mark", "time_ms": 29920,
                                   "event": 29, "active_effect": None, "dispel": None,
                                   "evidence": ["sample/fight 1/event 29"]})
        self.assertEqual(later, {"player": 2, "ability": 51, "name": "Mark", "time_ms": 30620, "event": 49,
                                 "dispel": {"ability": 91, "name": "Dispel", "time_ms": 30620, "event": 48,
                                            "source": 1},
                                 "active_effect": {"ability": 41, "name": "Frailty", "time_ms": 30000, "event": 37,
                                                   "end_ms": 30700, "end_event": 732, "duration_ms": 1800},
                                 "evidence": [f"sample/fight 1/event {n}" for n in (37, 48, 49, 732)]})
        self.assertEqual(match["players"], [1])
        for cited in (29, 49, 48, 37, 732):
            self.assertIn(f"sample/fight 1/event {cited}", match["evidence"])
        for changes in ({"time_ms": 30620}, {"end_ms": 30620}, {"end_ms": None, "end_event": None}):
            with self.subTest(changes=changes):
                original = first["applied"][1]
                first["applied"][1] = {**original, **changes}
                match, = overlap_findings(subject, [pull(2), pull(3)])
                self.assertIsNone(match["carrier_removals"][1]["active_effect"])
                first["applied"][1] = original

    def test_carrier_duration_is_unknown_when_its_application_has_no_valid_timer(self):
        subject = pull(1, wipe=True)
        effect = subject["attack_packets"][0]["applied"][1]
        for duration in (None, False, "1500", 0, -1, float("nan"), float("inf")):
            with self.subTest(duration=duration):
                effect["duration_ms"] = duration
                match, = overlap_findings(subject, [pull(2), pull(3)])
                active = match["carrier_removals"][1]["active_effect"]
                self.assertEqual(active["event"], 37)
                self.assertIsNone(active["duration_ms"])

    def test_missing_or_contradictory_status_identity_or_duplicate_starts_preserve_uncertainty(self):
        subject, clear, duplicate = pull(1, wipe=True), pull(2), pull(3)
        duplicate["start_epoch_ms"] = clear["start_epoch_ms"]
        for peers in ([clear], [clear, duplicate], [clear, {**pull(3), "has_echo": True}],
                      [clear, {**pull(3), "report_code": "other"}]):
            match, = overlap_findings(subject, peers)
            self.assertIsNone(match["first_carrier"])
            self.assertEqual(match["carrier_removals"], [])
            self.assertEqual(len(match["clears"]), 1)
        obstructed = pull(3)
        obstructed["attack_packets"][-1]["prior_removals"][0]["player"] = 1
        match, = overlap_findings(subject, [clear, obstructed])
        self.assertIsNone(match["second_carrier"])
        subject["attack_packets"][0]["prior_removals"].append({
            **subject["attack_packets"][0]["prior_removals"][0], "player": 2})
        match, = overlap_findings(subject, [clear, pull(3)])
        self.assertIsNone(match["carrier_status"])

    def test_clear_alone_is_insufficient_and_subject_may_have_only_one_affected_victim(self):
        subject = pull(1, wipe=True)
        partial, = overlap_findings(subject, [], closing_deaths={101, 108})
        self.assertEqual(partial["players"], [1, 2])
        self.assertFalse(partial["closing"])
        subject["death_events"].pop()
        later_death = pull(3)
        later_death["death_events"] = [{"player": 1, "time_ms": 34_000, "event": 71}]
        incomplete = pull(4)
        incomplete["attack_packets"][0]["applied"][0]["end_event"] = None
        incomplete["attack_packets"][0]["applied"][0]["end_ms"] = None
        missing_hp = pull(5)
        missing_hp["attack_packets"][1]["hits"][0]["hp"] = None
        rotated = pull(6)
        rotated["attack_packets"][0]["hits"].pop()
        repeated = pull(7)
        repeated["attack_packets"].insert(2, packet(65, 35_000, [1, 2], carrier=2))
        match, = overlap_findings(subject, [pull(2), later_death, incomplete, missing_hp, rotated, repeated])
        self.assertEqual(match["players"], [1])
        self.assertEqual([c["pull"] for c in match["clears"]], [2])

    def test_an_actual_second_lethal_packet_and_still_active_effect_are_required(self):
        for case in ("different_ability", "effect_ended", "recovery", "same_packet", "no_paired_death"):
            with self.subTest(case=case):
                subject = pull(1, wipe=True)
                first, second = subject["attack_packets"][:2]
                if case == "different_ability":
                    second["ability"] += 1
                elif case == "effect_ended":
                    for status in first["applied"]:
                        status["end_ms"] = second["time_ms"] - 1
                elif case == "recovery":
                    subject["recoveries"] = [{"player": p, "time_ms": 30_300, "event": 46 + p} for p in (1, 2)]
                elif case == "same_packet":
                    second["packet_id"] = first["packet_id"]
                else:
                    for d in subject["death_events"]:
                        d["hit"] = None
                self.assertEqual(overlap_findings(subject, [pull(2), pull(3)]), [])
