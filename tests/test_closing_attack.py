import unittest

from raid_analysis import engine
from raid_analysis.reporting.brief import pull_brief
from raid_analysis.reporting.html_report import render_report
from raid_analysis.service import ReportReview


def cast(at, packet, ability=41):
    return {"type": "cast", "timestamp": at, "sourceID": 20, "sourceInstance": 1,
            "abilityGameID": ability, "packetID": packet}


def hit(at, player, packet, *, ability=41, overkill=25):
    return {**cast(at, packet, ability), "type": "damage", "targetID": player,
            "amount": 100, "overkill": overkill}


def death(at, player, ability=41):
    return {"type": "death", "timestamp": at, "targetID": player,
            "killerID": 20, "killerInstance": 1, "killingAbilityGameID": ability}


def observation(events, players=(1, 2), fight_id=2):
    start = 25_000 * fight_id
    names = {41: "Surge", 42: "Spark", 43: "Sting", 44: "Combined DoTs"}
    report = {"code": "Example", "startTime": 500_000,
              "masterData": {"abilities": [{"gameID": k, "name": v} for k, v in names.items()],
                             "actors": [{"id": p, "subType": "Monk"} for p in players]}}
    fight = {"id": fight_id, "encounterID": 13, "difficulty": 7, "hasEcho": False, "kill": False,
             "inProgress": False, "startTime": start, "endTime": start + 10_000,
             "friendlyPlayers": list(players), "size": len(players), "enemyNPCs": [{"id": 20}]}
    return engine.observe(report, fight, [{**e, "timestamp": start + e["timestamp"]} for e in events])


def analyse(events, players=(1, 2), peers=()):
    return {**engine.analyse(observation(events, players), engine.learn(peers)), "pull": 2, "encounter": "Arena",
            "enemy_names": {20: "Clockwork Sentry"}}


class ClosingAttackTests(unittest.TestCase):
    def test_missed_tower_callout_needs_the_same_party_hit_and_player_targeted_controls(self):
        north = {"x": 40, "y": 10}
        south = {"x": 40, "y": 75}

        def wave(target, followup):
            return [
                {**cast(6100, 1, 42), "sourceResources": south, "targetID": target},
                {**cast(6100, 2, 42), "sourceResources": north, "sourceInstance": 2, "targetID": 2},
                {**hit(6200, 2, 2, ability=42, overkill=0), "sourceInstance": 2},
                {**cast(6500, 3, followup), "sourceResources": south},
                {**cast(6550, 4, 43), "sourceInstance": 2},
            ]

        events = [*wave(-1, 41), hit(6700, 1, 3), hit(6790, 2, 3), death(6800, 1), death(6900, 2)]
        repeat = observation([*wave(-1, 41), hit(6700, 1, 3, overkill=0), hit(6720, 2, 3, overkill=0)], fight_id=3)
        safe = observation(wave(1, 43), fight_id=4)
        contrary = observation(wave(1, 41), fight_id=5)
        result = analyse(events, peers=[repeat, safe])
        headline, lines = pull_brief(result)
        self.assertTrue(result["wipe_sequence"]["closing_attack"]["missed_tower_soak"])
        self.assertEqual(headline, "Missed tower soak (Spark south) · Surge killed 2")
        self.assertEqual(lines[0].text, "South Spark hit nobody. The other cast targeted a player.")
        self.assertEqual((lines[0].time_ms, lines[1].time_ms), (6100, 6500))
        self.assertIn("1/1 casts with no player target and 0/3 casts targeting a player", lines[0].note or "")
        self.assertNotIn("Compare other pulls", render_report("Example", ReportReview([result], [], 1)))
        diagonal = [{**e, "sourceResources": {"x": 55, "y": 10}} if e.get("sourceResources") == north else e
                    for e in events]
        self.assertEqual(pull_brief(analyse(diagonal, peers=[repeat, safe]))[0],
                         "Missed tower soak (Spark) · Surge killed 2")
        for peers in ([], [safe], [safe, repeat, contrary]):
            with self.subTest(peer_fights=[p["fight_id"] for p in peers]):
                headline, lines = pull_brief(analyse(events, peers=peers))
                self.assertNotIn("soak", headline)
                self.assertIsNone(lines[0].note)
                self.assertIn("hit nobody", lines[0].text)

        # A follow-up with the same name but no damage evidence can support a
        # cast comparison. It cannot confirm what happens if a tower is missed.
        undamaged = observation(wave(-1, 41), fight_id=3)
        weak = analyse(events, peers=[undamaged, safe])
        self.assertTrue(weak["tower_maps"])
        self.assertFalse(weak["wipe_sequence"]["closing_attack"]["missed_tower_soak"])
        headline, lines = pull_brief(weak)
        self.assertTrue(headline.startswith("Wipe trigger unknown · "))
        self.assertIn("1/1 casts with no player target", lines[0].note or "")

    def test_only_the_cast_with_the_actual_lethal_hits_is_shown_on_expansion(self):
        events = [
            cast(6200, 7), cast(6200, 8), hit(6300, 1, 7, overkill=0),
            hit(6400, 1, 8), hit(6430, 2, 8), death(6500, 2), death(6540, 1),
        ]
        result = analyse(events)
        sequence = result["wipe_sequence"]
        self.assertEqual(sequence["kind"], "party_loss")
        attack = sequence["closing_attack"]
        self.assertEqual((attack["source"], attack["name"], attack["event"], attack["time_ms"]),
                         (20, "Surge", 2, 6200))
        self.assertEqual((attack["hit_players"], attack["direct_deaths"]), (2, 2))
        refs = set(attack["evidence"])
        self.assertTrue({f"Example/fight 2/event {index}" for index in (2, 4, 5, 6, 7)} <= refs)
        self.assertNotIn("Example/fight 2/event 3", refs)
        _, lines = pull_brief(result)
        line, = [e for e in lines if e.cast_event == 2]
        self.assertEqual(line.time_ms, 6200)
        self.assertIn("Clockwork Sentry", line.text)
        self.assertIn("Surge", line.text)
        self.assertIn("2 hit, 2 killed", line.text)
        document = render_report("Example", ReportReview([result], [], 1))
        self.assertIn('<span class="clock">0:06.200</span>', document)
        self.assertIn(line.text, document)

    def test_another_credited_loss_does_not_inflate_the_hit_or_direct_death_count(self):
        events = [cast(6100, 31), cast(6100, 32, ability=42), hit(6200, 1, 31), hit(6250, 2, 31),
                  hit(6300, 4, 32, ability=42, overkill=0), hit(6350, 3, 31, overkill=0),
                  death(6400, 1), death(6500, 2), death(6700, 3, ability=43), death(6800, 4, ability=43)]
        result = analyse(events, players=(1, 2, 3, 4))
        sequence = result["wipe_sequence"]
        self.assertEqual(sequence["kind"], "linked_losses")
        self.assertEqual(result["deaths"], 4)
        attack = sequence["closing_attack"]
        self.assertEqual((attack["event"], attack["hit_players"], attack["direct_deaths"]), (1, 3, 2))
        self.assertFalse(attack["status_losses"])
        self.assertNotIn("Example/fight 2/event 5", attack["evidence"])
        self.assertIn("3 hit, 2 killed", pull_brief(result)[1][0].text)

    def test_incomplete_recipient_counts_keep_confirmed_direct_deaths(self):
        unknown = hit(6250, 3, 5, overkill=0)
        del unknown["packetID"]
        events = [cast(6200, 5), unknown, hit(6410, 1, 5), hit(6450, 2, 5),
                  death(6500, 1), death(6550, 2), death(6850, 3, ability=43)]
        result = analyse(events, players=(1, 2, 3))
        attack = result["wipe_sequence"]["closing_attack"]
        self.assertEqual((attack["event"], attack["hit_players"], attack["direct_deaths"]), (1, None, 2))
        line = pull_brief(result)[1][0]
        self.assertNotRegex(line.text, r"\d+ hit")
        self.assertIn("2 killed", line.text)

    def test_missing_ambiguous_or_separate_packets_cannot_identify_a_single_cast(self):
        first, second = hit(6400, 1, 9), hit(6450, 2, 9)
        missing = {key: value for key, value in second.items() if key != "packetID"}
        cases = {
            "one hit lacks a packet": [cast(6200, 9), first, missing],
            "duplicate cast packet": [cast(6200, 9), cast(6250, 9), first, second],
            "one death per cast": [cast(6200, 9), cast(6300, 10), first, hit(6450, 2, 10)],
        }
        for label, packets in cases.items():
            with self.subTest(label):
                result = analyse([*packets, death(6500, 1), death(6550, 2)])
                sequence = result["wipe_sequence"]
                self.assertEqual(sequence["kind"], "party_loss")
                self.assertIsNone(sequence.get("closing_attack"))
                _, lines = pull_brief(result)
                self.assertTrue(any("Surge" in e.text for e in lines))
                self.assertTrue(all(e.cast_event is None for e in lines))

    def test_followup_status_requires_the_same_cast_packet_on_the_victim(self):
        events = [cast(6000, 31), cast(6000, 32), hit(6200, 1, 31), hit(6230, 2, 31),
                  death(6400, 1), death(6500, 2)]
        for player, packet, loss in ((3, 31, 7900), (4, 32, 7910)):
            events.extend([
                {**cast(6100, packet, 43), "type": "applydebuff", "targetID": player, "extraAbilityGameID": 41},
                hit(6300, player, packet, overkill=0),
                {"type": "damage", "timestamp": 6900, "sourceID": 90, "targetID": player,
                 "abilityGameID": 44, "amount": 100, "overkill": 25, "tick": True},
                {**hit(6900, player, packet, ability=43), "tick": True, "simulated": True},
                death(loss, player, ability=43),
            ])
        result = analyse(events, players=(1, 2, 3, 4))
        attack = result["wipe_sequence"]["closing_attack"]
        self.assertEqual((attack["event"], attack["hit_players"], attack["direct_deaths"]), (1, 3, 2))
        status, = attack["status_losses"]
        self.assertEqual((status["name"], status["first_ms"], status["credited"], status["traced"]),
                         ("Sting", 7900, 2, 1))
        refs = set(attack["evidence"])
        self.assertTrue({f"Example/fight 2/event {i}" for i in (7, 8, 9, 10, 11, 16)} <= refs)
        self.assertTrue(refs.isdisjoint(f"Example/fight 2/event {i}" for i in (2, 12, 13, 14, 15)))

    def test_separate_lethal_waves_keep_their_own_timestamps(self):
        events = [cast(5000, 9), hit(5200, 1, 9), hit(5230, 2, 9), death(5300, 1), death(5330, 2),
                  cast(8100, 10, ability=42), hit(8300, 3, 10, ability=42), hit(8330, 4, 10, ability=42),
                  death(8400, 3, ability=42), death(8430, 4, ability=42)]
        result = analyse(events, players=(1, 2, 3, 4))
        sequence = result["wipe_sequence"]
        self.assertEqual(sequence["kind"], "linked_losses")
        self.assertIsNone(sequence.get("closing_attack"))
        _, lines = pull_brief(result)
        self.assertEqual([e.time_ms for e in lines], [5300, 8400])
        self.assertIn("Surge", lines[0].text)
        self.assertIn("Spark", lines[1].text)
        document = render_report("Example", ReportReview([result], [], 1))
        self.assertIn('<li><span class="clock">0:05.300</span> <span>Surge killed 2.</span></li>', document)
        self.assertIn('<li><span class="clock">0:08.400</span> <span>Spark killed 2.</span></li>', document)
