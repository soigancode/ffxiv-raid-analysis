import unittest

from raid_analysis import engine
from raid_analysis.mechanics.cast_reach import attach_cast_reaches


def observation(fight_id, x, y, *, conflicting=False, stale=False, amount=50, packet=5,
                miss=False, hp=100, earlier_death=False, bracket=False):
    start = fight_id * 1000
    fight = {"id": fight_id, "encounterID": 33, "difficulty": 17, "startTime": start,
             "endTime": start + 300, "kill": False, "inProgress": False, "hasEcho": False,
             "size": 1, "friendlyPlayers": [2], "enemyNPCs": [{"id": 80}]}
    report = {"code": "Trial", "startTime": 12000,
              "masterData": {"actors": [{"id": 2, "subType": "Bard"}],
                             "abilities": [{"gameID": 31, "name": "Pulse"}]}}
    action = {"sourceID": 80, "abilityGameID": 31, "sourceInstance": 4, "packetID": 5}
    events = [
        {**action, "timestamp": start + 70, "type": "cast", "sourceResources": {"x": 30, "y": 20}},
        {**action, "timestamp": start + (71 if stale else 70), "type": "calculateddamage", "targetID": 2,
         "targetResources": {"x": 30 + x, "y": 20 + y}},
        {**action, "timestamp": start + 140, "type": "damage", "targetID": 2, "packetID": packet,
         "amount": amount, "targetResources": {"x": 900, "y": 700}},
    ]
    if miss:
        # A same-time resource reading from an unrelated action can locate a
        # party member who was absent from the complete hostile cast packet.
        events[1].update(type="heal", amount=10, sourceID=2, abilityGameID=56, packetID=8,
                         targetResources={"x": 30 + x, "y": 20 + y, "hitPoints": hp, "maxHitPoints": 100})
        events.pop(2)
    if conflicting:
        events.append({**events[1], "targetResources": {**events[1]["targetResources"], "x": 0, "y": 15}})
    if earlier_death:
        events.insert(0, {"timestamp": start + 50, "type": "death", "targetID": 2})
    if bracket:
        for at in (50, 90):
            events.append({"timestamp": start + at, "type": "heal", "sourceID": 2, "targetID": 2, "amount": 10,
                           "targetResources": {"hitPoints": hp, "maxHitPoints": 100, "x": 30 + x, "y": 20 + y}})
    return engine.observe(report, fight, events)


def finding():
    def cast(event, source=80, instance: int | None = 4, x=10):
        return {"event": event, "source": source, "ability": 31, "instance": instance, "position": [x, 0]}

    return {"anchor": {"event": 1}, "evidence": [], "map_frames": [
        {"casts": [cast(1)]},
        {"casts": [cast(5), cast(6, instance=7, x=-10), cast(7, source=90), cast(8, instance=None)]},
        {"casts": [cast(9), cast(10, instance=7)]},
    ]}


class CastReachTests(unittest.TestCase):
    def test_requires_unique_exact_time_position_and_confirmed_positive_damage(self):
        measured = observation(1, 4, -7)["cast_hit_samples"]
        self.assertEqual(measured, [{"source": 80, "ability": 31, "offset": [4, -7], "events": [1, 2, 3]}])
        for changes in [{"conflicting": True}, {"stale": True}, {"amount": 0}, {"packet": 99}]:
            with self.subTest(changes=changes):
                self.assertFalse(observation(1, 4, -7, **changes)["cast_hit_samples"])

    def test_peer_hit_envelope_preserves_provenance_and_scopes_each_wave(self):
        peers = [observation(1, 3, 4), observation(2, -3, 0), observation(3, 0, -3)]
        subject = observation(5, 99, 0)
        duplicate = {**peers[0], "fight_id": 6}
        different = {**observation(7, 999, 0), "has_echo": True}
        learned = engine.learn([*peers, subject, duplicate, different])
        diagram = finding()
        attach_cast_reaches([diagram], subject, learned["reach_pulls"])
        casts = [cast for frame in diagram["map_frames"] for cast in frame["casts"]]
        refs = [f"Trial/fight 1/event {n}" for n in [1, 2, 3]]
        expected = {"observed_reach": 5, "pull_count": 3, "hit_count": 3, "status": "hits_only",
                    "nearest_miss": None, "miss_count": 0, "conflict_count": 0,
                    "miss_evidence": [], "hit_evidence": refs, "evidence": refs,
                    "display_basis": "exact", "display_radius": 5}
        self.assertEqual([(c["event"], c["footprint"]) for c in casts if "footprint" in c],
                         [(1, expected), (5, expected), (6, expected)])
        self.assertEqual(diagram["evidence"], expected["evidence"])

    def test_complete_live_non_recipients_bound_or_contradict_the_same_circle(self):
        hits = [observation(1, 3, 4), observation(2, -3, 0), observation(3, 0, -3)]
        subject = observation(9, 0, 0, miss=True)
        outside = observation(4, 0, -9, miss=True)
        inside = observation(5, 0, 2, miss=True)
        edge = observation(6, 0, 5, miss=True)
        for peers, status, nearest, conflicts, nearest_fight in (
            ([outside], "bounded", 9, 0, 4), ([outside, inside, edge], "contradicted", 2, 2, 5),
        ):
            diagram = finding()
            attach_cast_reaches([diagram], subject, engine.learn([*hits, *peers, subject])["reach_pulls"])
            footprint = diagram["map_frames"][0]["casts"][0]["footprint"]
            self.assertEqual((footprint["status"], footprint["observed_reach"], footprint["nearest_miss"]),
                             (status, 5, nearest))
            self.assertEqual((footprint["miss_count"], footprint["conflict_count"]), (len(peers), conflicts))
            sources = [f"Trial/fight {nearest_fight}/event {n}" for n in (1, 2)]
            self.assertEqual(footprint["miss_evidence"], sources)
            self.assertTrue(set(sources).issubset(diagram["evidence"]))

    def test_negative_witness_requires_one_exact_live_position_and_a_complete_cast(self):
        self.assertEqual(observation(1, 2, 0, miss=True, hp=0)["cast_miss_samples"], [])
        for changes in ({"earlier_death": True}, {"stale": True}, {"conflicting": True}):
            with self.subTest(changes=changes):
                self.assertEqual(observation(1, 2, 0, miss=True, **changes)["cast_miss_samples"], [])
        self.assertEqual(observation(1, 2, 0, packet=99)["cast_miss_samples"], [])
        self.assertEqual(observation(1, 2, 0, amount=0)["cast_miss_samples"], [])

    def test_stationary_interval_validates_on_other_pulls_and_preserves_a_moving_outlier(self):
        hits = [observation(i, x, y, bracket=True) for i, x, y in ((1, 4, 0), (2, 0, 3), (3, -3, -2))]
        misses = [observation(i, x, y, miss=True, bracket=True)
                  for i, x, y in ((4, 8, 0), (5, 0, 9), (6, -8, -8))]
        outlier = observation(7, 0, 12)
        diagram = finding()
        attach_cast_reaches([diagram], observation(8, 1, 1), engine.learn([*hits, *misses, outlier])["reach_pulls"])
        footprint = diagram["map_frames"][0]["casts"][0]["footprint"]
        self.assertEqual((footprint["observed_reach"], footprint["conflict_count"]), (12, 3))
        self.assertEqual((footprint["display_basis"], footprint["display_radius"]), ("stationary", 6))
        bounds = footprint["stationary"]
        self.assertEqual((bounds["lower"], bounds["upper"], bounds["holdout_tests"]), (4, 8, 6))
        self.assertEqual((bounds["holdout_errors"], bounds["midpoint_errors"]), (0, 0))
        self.assertEqual((bounds["holdout_decisive_hits"], bounds["holdout_decisive_misses"]), (2, 2))
        self.assertIn("Trial/fight 1/event 4", bounds["evidence"])
        self.assertTrue(set(bounds["evidence"]).issubset(diagram["evidence"]))
        # A two-sided, independently bracketed interval survives missing
        # exact-time locations. Its source and upper bound remain explicit.
        independent = finding()
        peers = [{**p, "cast_hit_samples": []} for p in [*hits, *misses]]
        attach_cast_reaches([independent], observation(8, 1, 1), engine.learn(peers)["reach_pulls"])
        bracket = independent["map_frames"][0]["casts"][0]["footprint"]
        self.assertEqual((bracket["status"], bracket["observed_reach"], bracket["display_radius"]),
                         ("insufficient", None, 6))
        # A bracket-only non-recipient inside an observed hit prevents using
        # the stationary interval even when the exact-time observations separate.
        conflict = finding()
        inner = observation(10, 0, 1, miss=True, stale=True, bracket=True)
        attach_cast_reaches([conflict], observation(8, 1, 1), engine.learn([*hits, *misses, inner])["reach_pulls"])
        rejected = conflict["map_frames"][0]["casts"][0]["footprint"]
        self.assertEqual((rejected["status"], rejected["display_basis"]), ("bounded", "exact"))
        self.assertEqual(rejected["stationary"]["status"], "contradicted")
        self.assertEqual(rejected["stationary"]["upper"], 1)

    def test_lethal_wave_does_not_turn_the_other_calculated_target_into_a_miss(self):
        report = {"code": "Test", "startTime": 50000, "masterData": {
            "actors": [{"id": 2, "subType": "Bard"}, {"id": 3, "subType": "Sage"}], "abilities": []}}
        fight = {"id": 1, "encounterID": 3, "difficulty": 4, "startTime": 1000, "endTime": 2000,
                 "hasEcho": False, "kill": False, "inProgress": False, "size": 2,
                 "friendlyPlayers": [2, 3], "enemyNPCs": [{"id": 8}]}
        alive = {"x": 40, "y": 0, "hitPoints": 100, "maxHitPoints": 100}
        cast = {"type": "cast", "timestamp": 1300, "sourceID": 8, "sourceInstance": 1,
                "abilityGameID": 30, "packetID": 16, "sourceResources": {"x": 0, "y": 0}}
        sibling = {**cast, "sourceInstance": 2, "packetID": 17, "sourceResources": {"x": 10, "y": 0}}
        events = [
            {"timestamp": 1250, "type": "heal", "targetID": 2, "amount": 1, "targetResources": alive},
            cast, sibling,
            {**cast, "type": "calculateddamage", "targetID": 2, "targetResources": alive},
            {**sibling, "type": "calculateddamage", "targetID": 2, "targetResources": alive},
            {**sibling, "type": "damage", "timestamp": 1350, "targetID": 2, "amount": 100,
             "overkill": 10, "targetResources": {**alive, "hitPoints": 0}},
            {"type": "death", "timestamp": 1360, "targetID": 2},
        ]
        result = engine.observe(report, fight, events)
        first, second = result["resolved_casts"]
        self.assertIsNone(first["hit_players"])
        self.assertEqual(second["hit_players"], 1)
        self.assertEqual(result["cast_miss_samples"], [])
        sample, = result["cast_stationary_samples"]
        self.assertEqual((sample["hit"], sample["offset"]), (True, [30, 0]))
        self.assertTrue({1, 3, 6}.issubset(sample["events"]))
        # A zero from an unrelated post-death sample cannot close a bracket.
        events[5] = {**events[5], "targetResources": {"hitPoints": 0, "maxHitPoints": 100}}
        events.append({"type": "heal", "timestamp": 1400, "targetID": 2, "amount": 0,
                       "targetResources": {**alive, "hitPoints": 0}})
        self.assertEqual(engine.observe(report, fight, events)["cast_stationary_samples"], [])

    def test_one_sided_or_single_pull_samples_do_not_establish_surrounding_reach(self):
        subject = observation(5, 5, 0)
        for peers in [[observation(1, 0, 4), observation(2, 6, 0), observation(3, 0, -4)],
                      [observation(1, 10, 4)]]:
            with self.subTest(peers=len(peers)):
                diagram = finding()
                attach_cast_reaches([diagram], subject, engine.learn(peers)["reach_pulls"])
                self.assertFalse(any("footprint" in c for f in diagram["map_frames"] for c in f["casts"]))
