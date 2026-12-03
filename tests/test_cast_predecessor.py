import unittest

from raid_analysis.mechanics.cast_context import CONTEXT_MS, resolved_casts
from raid_analysis.mechanics.cast_predecessor import comparison_casts, preceding_cast


def cast(event, at, ability, *, instance: int | None = 1, target=None, x: int | None = 4, source=73):
    return {"event": event, "time_ms": at, "source": source, "ability": ability,
            "instance": instance, "target": target, "position": None if x is None else [x, 6], "hit_players": 0}


def pull(number, events, **kwargs):
    return {"report_code": "Example", "fight_id": number, "start_epoch_ms": 100_000 * number,
            "party_size": 2, "players": [1, 2], "encounter_id": 81, "has_echo": False, "difficulty": 7,
            "abilities": {"31": {"name": "Falling Stone"}}, "duration_ms": 30_000, "resolved_casts": events, **kwargs}


class CastPredecessorTests(unittest.TestCase):
    def test_extract_keeps_explicit_target_and_leaves_an_absent_target_unknown(self):
        rows = [(n * 100, n, {"type": "cast", "sourceID": 3, "abilityGameID": 7, **extra})
                for n, extra in enumerate(({}, {"targetID": -1}, {"targetID": 1}), 1)]
        self.assertEqual([c["target"] for c in resolved_casts(rows, {1, 2}, {3})], [None, -1, 1])

    def test_paired_casts_use_explicit_targets_independent_of_damage_and_deduplicate_peers(self):
        first, sibling, hit = cast(9, 100, 31, target=-1), cast(10, 100, 31, instance=2, x=-4, target=1), cast(20, 650, 63)
        subject = pull(10, [first, {**sibling, "hit_players": 1, "hits": [[1, 12]]}, hit])
        one = pull(1, [first, sibling, hit])
        two = pull(2, [cast(4, 97, 31, target=2), cast(5, 97, 31, instance=2, x=-3, target=1),
                       cast(8, 205, 87), cast(11, 350, 63)])
        unknown = pull(3, [cast(4, 97, 31), cast(5, 97, 31, instance=2, x=-3, target=87)])
        # A player target can take zero damage, and a later same-name attack after an intervening cast
        # is not the next resolved cast. The second instance has a complete quiet window.
        participants = [one, two, unknown, subject, {**one, "fight_id": 5}, {**two, "fight_id": 6, "has_echo": True}]
        peers = [{**p, "comparison_casts": comparison_casts(p)} for p in participants]
        info = preceding_cast(subject, hit, peers)
        assert info is not None
        self.assertEqual((info["time_ms"], info["name"], info["event"], info["same_position"], info["target_kind"]),
                         (100, "Falling Stone", 9, True, "no_player"))
        self.assertEqual(info["companions"], [{"event": 10, "instance": 2, "target_kind": "player", "hit_players": 1}])
        self.assertEqual(info["evidence"], [f"Example/fight 10/event {n}" for n in (9, 10, 12, 20)])
        groups = info["comparisons"]
        self.assertEqual(groups["no_player"], {"casts": 1, "followed": 1, "pulls": 1, "examples": [
            {"fight_id": 1, "event": 9, "next_event": 20, "followed": True}]})
        self.assertEqual((groups["player"]["casts"], groups["player"]["followed"], groups["player"]["pulls"]), (3, 0, 2))
        self.assertIn({"fight_id": 2, "event": 4, "next_event": 8, "followed": False}, groups["player"]["examples"])
        self.assertEqual(comparison_casts(unknown), [])

    def test_incomplete_cast_windows_and_ambiguous_neighbours_do_not_supply_negative_controls(self):
        pair = [cast(1, 100, 31, target=-1), cast(2, 100, 31, instance=2, x=-4, target=1)]
        early_end = pull(1, pair, duration_ms=500)
        self.assertEqual(comparison_casts(early_end), [])
        finished = pull(2, [*pair, cast(3, 150, 63)], duration_ms=500)
        rows = comparison_casts(finished)
        self.assertEqual([(r["event"], r["next_event"]) for r in rows], [(1, 3)])
        for interrupts in ([cast(4, 130, 40, instance=None)], [cast(4, 130, 40), cast(5, 130, 50)]):
            with self.subTest(interrupts=interrupts):
                ambiguous = pull(1, [*pair, *interrupts, cast(3, 150, 63)])
                self.assertIsNone(preceding_cast(ambiguous, ambiguous["resolved_casts"][-1], []))
                self.assertFalse(any(c["event"] == 1 for c in comparison_casts(ambiguous)))

    def test_direction_is_relative_to_one_axis_aligned_companion(self):
        first = {**cast(4, 100, 31, target=-1), "position": [16, 24]}
        hit = cast(9, 500, 35)
        for peers, direction in (
            ([[16, 14]], "south"), ([[16, 34]], "north"), ([[6, 24]], "east"), ([[26, 24]], "west"),
            ([[6, 14]], None), ([[16, 24]], None), ([None], None), ([], None), ([[6, 24], [26, 24]], None),
        ):
            with self.subTest(peers=peers):
                group = [{**cast(n, 100, 31, instance=n - 3, target=1), "position": point}
                         for n, point in enumerate(peers, 5)]
                info = preceding_cast(pull(1, [first, *group, hit]), hit, [])
                assert info is not None
                self.assertEqual(info["relative_to_companion"], direction)
                if direction:
                    self.assertIn("Example/fight 1/event 5", info["evidence"])

    def test_same_time_or_unknown_instance_or_excessive_gap_cannot_identify_a_predecessor(self):
        start = cast(10, 250, 31)
        for hit in (cast(11, 250, 35), cast(11, 270, 35, instance=None),
                    cast(11, 270, 35, instance=2), cast(11, 270, 35, source=81),
                    cast(11, 251 + CONTEXT_MS, 35)):
            with self.subTest(hit=hit):
                self.assertIsNone(preceding_cast(pull(1, [start, hit]), hit, []))
        hit = cast(11, 280, 35, x=None)
        result = preceding_cast(pull(1, [start, hit]), hit, [])
        assert result is not None
        self.assertIsNone(result["same_position"])
        self.assertEqual(result["target_kind"], "unknown")
        self.assertEqual(result["comparisons"], {})
