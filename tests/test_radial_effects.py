import unittest

from raid_analysis.mechanics.radial_effects import map_effect_intervals


def change(at, n, kind, source=53, player=3, ability=70, **extra):
    return at, n, {"type": kind, "targetID": player, "sourceID": source, "abilityGameID": ability, **extra}


class RadialEffectTests(unittest.TestCase):
    def intervals(self, records, players=None):
        packet = {"effects": [{"ability": 70, "kind": "applydebuff"}]}
        episode = {"anchors": [{"time_ms": 1000}], "carriers": [
            {"player": 3, "followup": packet, "excluded": None, "removal_ms": 2000},
            {"player": 4, "followup": None, "excluded": None, "removal_ms": 2200}]}
        return map_effect_intervals(records, [episode], {70: "Exposed"}, players)

    def test_unbound_and_different_attack_applications_refresh_and_receiver_windows(self):
        rows = [change(100, 1, "applydebuff", duration=500),
                change(900, 2, "applydebuff", sourceInstance=1, duration=3300),
                change(1200, 3, "refreshdebuff", source=68, sourceInstance=8, duration=5000, extraAbilityGameID=901),
                change(1300, 4, "removedebuff", source=53, sourceInstance=1),
                change(1360, 5, "removedebuff", source=68, sourceInstance=9),
                change(1400, 6, "removedebuff", source=68, sourceInstance=8),
                change(1500, 7, "applydebuff", player=4, duration=200, packetID=440),
                change(1950, 8, "removedebuff", player=4),
                change(2000, 9, "applydebuff", player=18, duration=3200),
                change(2700, 10, "applydebuff", ability=98, duration=1000),
                change(16000, 11, "applydebuff", duration=1250)]
        actual = self.intervals(rows[::-1])
        self.assertEqual([(r["player"], r["event"], r["time_ms"], r["duration_ms"], r["end_ms"], r["end_event"])
                          for r in actual], [(3, 2, 900, 3300, 1300, 4), (3, 3, 1200, 5000, 1400, 6),
                                            (4, 7, 1500, 200, 1700, None)])
        self.assertTrue(all(r["name"] == "Exposed" and r["ability"] == 70 for r in actual))
        party = self.intervals(rows, {3, 4, 18, 19})
        self.assertEqual([(r["player"], r["event"]) for r in party], [(3, 2), (3, 3), (4, 7), (18, 9)])

    def test_two_sources_need_independent_evidence_to_keep_both_timers_after_reapplication(self):
        rows = [change(1000, 1, "applydebuff", duration=1000), change(1150, 2, "applydebuff", source=88, duration=700),
                change(1300, 3, "removedebuff", source=88), change(1450, 4, "removedebuff", source=-1)]
        self.assertEqual([(r["event"], r["end_ms"]) for r in self.intervals(rows)], [(1, 1150), (2, 1300)])
        same_time = [change(1000, 1, "applydebuff", duration=1000), change(1000, 2, "applydebuff", source=88, duration=700)]
        self.assertEqual(self.intervals(same_time), [])
        proved = same_time + [change(1100, 3, "removedebuff", source=88), change(1400, 4, "removedebuff")]
        self.assertEqual([(r["event"], r["end_ms"]) for r in self.intervals(proved)], [(1, 1400), (2, 1100)])

    def test_boundaries_ties_stacks_explicit_dispels_and_unknown_durations(self):
        rows = [change(1000, 1, "applydebuff", duration=2000), change(1100, 2, "death"),
                change(1100, 3, "applydebuff", duration=3800), change(1150, 4, "resurrect"),
                change(1200, 5, "applydebuff", duration=4400),
                change(1300, 6, "applydebuffstack", duration=6000),
                change(1400, 7, "refreshdebuff", duration=2200),
                change(1450, 8, "dispel", ability=85, source=76, extraAbilityGameID=70),
                change(1500, 9, "applydebuff", duration=300), change(1500, 10, "refreshdebuff", duration=5000),
                change(1550, 11, "applydebuff", duration=1000), change(1600, 12, "removedebuffstack", source=-1),
                change(1650, 13, "applydebuff"), change(1700, 14, "removedebuff"),
                change(1750, 15, "applydebuff"), change(1751, 16, "refreshdebuff", simulated=True, duration=2000)]
        actual = self.intervals(rows)
        self.assertEqual([(r["event"], r["end_ms"], r["end_event"]) for r in actual],
                         [(1, 1100, 2), (5, 1300, 6), (7, 1450, 8), (11, 1600, 12),
                          (13, 1700, 14), (15, 1751, None)])
