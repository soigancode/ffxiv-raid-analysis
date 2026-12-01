import unittest

from raid_analysis.mechanics.status_evidence import Record, link_status_origins


def row(at, number, kind, **fields):
    return (at, number, {"type": kind, "targetID": 1, **fields})


def status_chain():
    attack = {"sourceID": 10, "sourceInstance": 2, "packetID": 97}
    return [
        row(100, 1, "applydebuff", **attack, abilityGameID=500, extraAbilityGameID=30),
        row(600, 2, "damage", **attack, abilityGameID=30, amount=400),
        row(1300, 3, "damage", sourceID=90, abilityGameID=901, amount=100, overkill=25, tick=True),
        row(1300, 4, "damage", **attack, abilityGameID=500, amount=100, overkill=25,
            tick=True, simulated=True),
        row(1301, 5, "removedebuff", sourceID=10, sourceInstance=2, abilityGameID=500),
        row(3400, 6, "death", killerID=10, killerInstance=2, killingAbilityGameID=500),
    ]


def trace(rows) -> Record | None:
    death: Record = {"event": 6, "player": 1, "killer": 10, "killing_ability": 500}
    link_status_origins(sorted(rows), [death], {10}, {30: "Rupture", 901: "Combined DoTs"}, 5000)
    return death.get("status_origin")


class TestStatusEvidence(unittest.TestCase):
    def test_delayed_death_links_to_observed_hit_and_active_status_at_tick(self):
        self.assertEqual(trace(status_chain()), {"name": "Rupture", "ability": 30,
                                                "evidence": [1, 2, 3, 4, 6]})

    def test_packet_and_source_instance_agreement_required(self):
        for index, changes in [
            (0, {"sourceInstance": 3}), (0, {"extraAbilityGameID": 31}),
            (1, {"packetID": 95}), (1, {"simulated": True}), (1, {"targetID": 2}),
            (3, {"sourceInstance": 1}), (3, {"packetID": 99}), (5, {"killerInstance": 1}),
        ]:
            with self.subTest(index=index, changes=changes):
                rows = status_chain()
                rows[index][2].update(changes)
                self.assertIsNone(trace(rows))

    def test_independently_reported_lethal_tick_required(self):
        for index, changes in [
            (2, {"simulated": True}), (2, {"overkill": 0}), (2, {"tick": False}),
            (2, {"abilityGameID": 700}), (2, {"packetID": 12}),
            (3, {"overkill": 28}), (3, {"amount": 80}), (3, {"tick": False}),
        ]:
            with self.subTest(index=index, changes=changes):
                rows = status_chain()
                rows[index][2].update(changes)
                self.assertIsNone(trace(rows))

    def test_stale_status_ambiguous_tick_and_intervening_recovery(self):
        for additional in [
            row(1100, 7, "resurrect"), row(1100, 7, "death"),
            row(1150, 7, "removedebuff", sourceID=10, sourceInstance=2, abilityGameID=500),
            row(1150, 7, "refreshdebuff", sourceID=10, sourceInstance=2, abilityGameID=500),
            row(1150, 7, "applydebuffstack", sourceID=10, sourceInstance=2, abilityGameID=500),
            row(1300, 7, "damage", simulated=True, amount=18, tick=True, sourceID=7, abilityGameID=88),
            row(1300, 7, "heal", amount=150), row(2000, 7, "heal", amount=150),
            row(2000, 7, "damage", amount=100, sourceID=10, abilityGameID=30),
            row(2000, 7, "cast", sourceID=1, targetID=10),
        ]:
            with self.subTest(additional=additional):
                self.assertIsNone(trace([*status_chain(), additional]))
        rows = status_chain()
        rows[-1] = (6400, *rows[-1][1:])
        self.assertIsNone(trace(rows))

    def test_other_victims_and_other_enemy_instances_do_not_cancel_a_verified_link(self):
        others = [
            row(100, 9, "applydebuffstack", sourceID=10, sourceInstance=2, abilityGameID=500),
            row(999, 10, "begincast", sourceID=1, targetID=10),
            row(1250, 7, "removedebuff", sourceID=10, sourceInstance=1, abilityGameID=500),
            row(1800, 11, "heal", targetID=None, amount=150),
            row(1900, 8, "heal", targetID=2, amount=150),
        ]
        self.assertEqual(trace([*status_chain(), *others]),
                         {"name": "Rupture", "ability": 30, "evidence": [1, 2, 3, 4, 6]})

    def test_application_recorded_after_real_tick_cannot_explain_it(self):
        rows = status_chain()
        rows[0] = (1300, 7, rows[0][2])
        rows[3] = (1300, 8, rows[3][2])
        self.assertIsNone(trace(rows))
