import unittest

from raid_analysis.mechanics.area_map import area_maps, comparison_sequences
from test_directional_shapes import volley


def observation(fight, casts, *, clear=False, coverage=2000):
    hp = [{"time_ms": at, "event": n, "hp": 100, "max_hp": 100} for at, n in [(800, 1), (coverage, 100)]]
    return {"report_code": "Example", "fight_id": fight, "start_epoch_ms": fight, "encounter_id": 1,
            "difficulty": 7, "has_echo": False, "classified_roster": True, "party_size": 1, "players": [1],
            "outcome": "clear" if clear else "wipe", "resolved_casts": casts, "map_health": {"1": hp}}


def avoidable(subject, clear):
    peer = {**clear, "area_controls": comparison_sequences(clear)}
    maps = area_maps(subject, [peer])
    hit, = [h for m in maps for f in m["map_frames"] for c in f["casts"] for h in c["hits"]]
    return bool(hit.get("avoidable_evidence"))


def struck_wave():
    casts = volley()
    casts[0].update(hit_players=1, hits=[[1, 50]], hit_amounts={"50": 20}, hit_times_ms={"50": 1500})
    return casts


class AreaCoverageTests(unittest.TestCase):
    def test_split_volley_keeps_each_cast_times_original_party_samples(self):
        casts = struck_wave()
        # Move the hit to the last emitter. This makes its later cast time
        # the party clock while the earlier two updates keep their own samples.
        casts[-1].update({k: casts[0][k] for k in ("hits", "hit_players", "hit_times_ms", "hit_amounts")})
        casts[0].update(hits=[], hit_players=0, hit_times_ms={}, hit_amounts={})
        subject = observation(1, casts)
        subject["map_positions"] = {"1": [
            {"event": event, "time_ms": at, "position": point}
            for event, at, point in [(7, 1000, [0, 0]), (8, 1020, [5, 0]), (9, 1072, [17, 0])]
        ]}
        finding, = area_maps(subject, [])
        frame, = finding["map_frames"]
        self.assertEqual(frame["time_ms"], 1072)
        self.assertEqual(frame["players"][0]["position"], [17, 0])
        first, middle = (frame["cast_positions"][t] for t in ("1000", "1038"))
        self.assertEqual(first["players"][0]["position"], [0, 0])
        self.assertEqual([middle[k][0]["event"] for k in ("players", "next_positions")], [8, 9])
        self.assertEqual(set(frame["cast_positions"]), {"1000", "1038"})

    def test_incomplete_neighbour_blocks_comparison_on_either_pull(self):
        incomplete = {**volley(at=5000, first=80)[0], "position": None}
        subject, clear = struck_wave(), volley()
        self.assertTrue(avoidable(observation(1, subject), observation(2, clear, clear=True)))
        for local_extra, clear_extra in (([incomplete], []), ([], [incomplete])):
            with self.subTest(local=bool(local_extra)):
                self.assertFalse(avoidable(observation(1, subject + local_extra),
                                           observation(2, clear + clear_extra, clear=True)))
        unrelated = {**incomplete, "ability": 42}
        self.assertTrue(avoidable(observation(1, subject + [unrelated]), observation(2, clear, clear=True)))

    def test_clear_life_must_cover_the_application_delay_after_the_last_subcast(self):
        subject = observation(1, struck_wave())
        # The hit arrived 500 ms after its cast. The last clear subcast was at 1072.
        self.assertFalse(avoidable(subject, observation(2, volley(), clear=True, coverage=1571)))
        self.assertTrue(avoidable(subject, observation(2, volley(), clear=True, coverage=1572)))

    def test_a_source_identified_only_by_another_pull_cannot_certify_avoidance(self):
        for local_inferred in (True, False):
            subject, clear = struck_wave(), volley()
            (subject if local_inferred else clear)[0]["roster_evidence"] = [3]
            with self.subTest(local=local_inferred):
                self.assertFalse(avoidable(observation(1, subject), observation(2, clear, clear=True)))
