import unittest

from raid_analysis.mechanics.packet_evidence import attack_packets


def event(time, number, kind, source=90, instance: int | None = 2, player=1, ability=100,
          packet: int | None = 20, **other):
    return (time, number, {"type": kind, "sourceID": source, "sourceInstance": instance,
                           "targetID": player, "abilityGameID": ability, "packetID": packet, **other})


def extract(rows):
    return attack_packets(sorted(rows), {1, 2}, {90, 91}, {100: "Pulse", 200: "Hex"})


class PacketEvidenceTests(unittest.TestCase):
    def test_dispel_credits_only_the_explicit_action_for_this_recipient_and_status(self):
        removal = event(80, 5, "removedebuff", ability=400, packet=None, source=-1)
        packet_rows = [event(100, 10, "cast"), event(100, 11, "applydebuff", ability=200, extraAbilityGameID=100),
                       event(125, 12, "damage", amount=60)]

        def dispel(at=80, number=6, source=2, effect=400, **options):
            return event(at, number, "dispel", source=source, ability=300, extraAbilityGameID=effect, **options)

        def observed(*rows):
            packet, = extract([*packet_rows, *rows])
            return next(r for r in packet["prior_removals"] if r["event"] == 5).get("dispel")

        for actor, number in ((2, 4), (1, 6), (90, 6), (-1, 4)):
            with self.subTest(actor=actor, number=number):
                self.assertEqual(observed(removal, dispel(source=actor, number=number)),
                                 {"source": actor if actor > 0 else None, "event": number, "ability": 300,
                                  "time_ms": 80, "name": "Ability 300"})
        for records in (
            [removal], [removal, dispel(effect=402)], [removal, dispel(player=2)], [removal, dispel(at=79)],
            [removal, dispel(simulated=True)], [removal, dispel(), dispel(source=1, number=7)],
            [removal, dispel(), event(80, 7, "removedebuff", ability=400)],
            [removal, dispel(), event(80, 7, "refreshdebuff", ability=400)],
            [removal, dispel(), event(80, 7, "death")],
            [event(80, 5, "removedebuff", ability=400, extraAbilityGameID=999), dispel()],
            [event(80, 5, "removedebuff", ability=400, packet=9), dispel(packet=15)],
            [event(80, 5, "removedebuff", ability=400, source=1)],
        ):
            with self.subTest(records=records):
                self.assertIsNone(observed(*records))

    def test_retains_ordered_multi_target_status_and_damage_without_a_death(self):
        rows = [
            event(75, 1, "removedebuff", source=-1, instance=None, ability=400, packet=None),
            event(100, 2, "cast", player=-1),
            event(100, 3, "calculateddamage", amount=100, targetResources={"hitPoints": 155}),
            event(100, 4, "applydebuff", ability=200, extraAbilityGameID=100, duration=1400),
            event(100, 5, "applydebuff", player=2, ability=200, extraAbilityGameID=100),
            event(500, 6, "damage", amount=100, targetResources={"hitPoints": 55, "maxHitPoints": 200}),
            event(500, 7, "damage", player=2, amount=0, absorbed=100),
            event(1410, 8, "removedebuff", ability=200, packet=None),
            event(1510, 9, "cast", player=2, packet=33),
            event(1510, 10, "removedebuff", player=2, ability=200, packet=None),
            event(1560, 11, "damage", player=2, packet=33, amount=25),
            event(1620, 12, "cast", ability=123, packet=37),
            event(1640, 13, "damage", ability=123, packet=37, amount=40),
        ]
        first, second = extract(rows)
        self.assertEqual((first["source"], first["instance"], first["ability"], first["event"]), (90, 2, 100, 2))
        self.assertEqual([r["event"] for r in first["prior_removals"]], [1])
        self.assertEqual([r["event"] for r in second["prior_removals"]], [8])
        self.assertEqual([(a["player"], a["event"], a["end_event"], a["end_ms"]) for a in first["applied"]],
                         [(1, 4, 8, 1410), (2, 5, 10, 1510)])
        self.assertEqual(first["applied"][0]["duration_ms"], 1400)
        self.assertEqual(first["hits"][0], {"player": 1, "time_ms": 500, "event": 6, "amount": 100,
                                            "overkill": None, "hp": 55, "max_hp": 200,
                                            "snapshot_hp": 155, "snapshot_event": 3, "snapshot_amount": 100})
        self.assertEqual(first["hits"][1]["amount"], 0)
        self.assertEqual((second["cast_target"], second["hits"][0]["event"]), (2, 11))

    def test_different_instances_ambiguous_packets_and_estimates_cannot_supply_actual_damage(self):
        cast = event(110, 1, "cast")
        debuff = event(111, 9, "applydebuff", ability=200, extraAbilityGameID=100)
        baseline = [cast, debuff, event(150, 2, "damage", amount=50)]
        self.assertEqual(len(extract(baseline)), 1)
        for extra in [
            event(130, 3, "cast"), event(160, 3, "damage", amount=15),
        ]:
            with self.subTest(extra=extra):
                self.assertEqual(extract([*baseline, extra]), [])
        for changes in [
            {"instance": 4}, {"source": 91}, {"player": 10}, {"ability": 17}, {"packet": None},
            {"packet": 8}, {"simulated": True}, {"tick": True},
        ]:
            with self.subTest(changes=changes):
                self.assertEqual(extract([cast, debuff, event(150, 2, "damage", amount=55, **changes)]), [])
        self.assertEqual(extract([event(200, 1, "cast"), debuff, baseline[2]]), [])

    def test_uncertain_status_end_and_unrelated_application_are_excluded(self):
        initial = [event(100, 1, "cast"), event(110, 2, "applydebuff", ability=200, extraAbilityGameID=100),
                   event(120, 3, "damage", amount=10)]
        for later in [
            event(130, 4, "death"), event(130, 4, "resurrect"),
            event(130, 4, "refreshdebuff", ability=200, packet=None),
            event(130, 4, "refreshdebuff", source=-1, instance=None, ability=200, packet=None),
            event(130, 4, "removedebuff", ability=200, source=-1),
        ]:
            with self.subTest(later=later):
                packet, = extract([*initial, later, event(200, 5, "removedebuff", ability=200)])
                self.assertIsNone(packet["applied"][0]["end_event"])
        packet, = extract([*initial, event(135, 4, "applydebuff", extraAbilityGameID=31, ability=201),
                            event(136, 5, "applydebuff", player=2, extraAbilityGameID=100, ability=202),
                            event(140, 6, "removedebuff", instance=3, ability=200, packet=None),
                            event(145, 7, "removedebuff", ability=200, packet=None)])
        self.assertEqual([(a["ability"], a["end_event"]) for a in packet["applied"]], [(200, 7)])
