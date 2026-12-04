import unittest

from raid_analysis.engine import analyse, learn
from raid_analysis.mechanics.area_map import opening_avoidable_losses
from raid_analysis.reporting.brief import pull_brief
from test_engine import observation


def position(player, at):
    return {"timestamp": at, "type": "position", "sourceID": player,
            "sourceResources": {"x": player * 10, "y": 2, "hitPoints": 100, "maxHitPoints": 100}}


def area_subject(*, damage=True, fight=1, start=1_000, echo=False):
    events = [position(1, 200), position(2, 200)]
    for move, instance in [(101, 1), (102, 2)]:
        events.append({"timestamp": 400, "type": "cast", "sourceID": 99, "targetID": -1, "sourceInstance": instance,
                       "abilityGameID": move, "packetID": instance, "sourceResources": {"x": instance, "y": 0}})
    if damage:
        for player, ability, left in [(1, 101, 0), (2, 102, 40)]:
            packet = {"sourceID": 99, "sourceInstance": player, "abilityGameID": ability,
                      "packetID": player, "targetID": player, "amount": 110 if left == 0 else 60}
            point = {"x": 10 * player, "y": 2, "maxHitPoints": 100}
            events += [{**packet, "type": "calculateddamage", "timestamp": 400,
                        "targetResources": {**point, "hitPoints": 100}},
                       {**packet, "type": "damage", "timestamp": 550, "overkill": 10 if left == 0 else 0,
                        "targetResources": {**point, "hitPoints": left}}]
            if left:
                # The shield and damage records differ on exact HP. Both show life.
                events.append({**packet, "type": "absorbed", "timestamp": 550,
                               "targetResources": {**point, "hitPoints": 100}})
        events.append({"type": "death", "timestamp": 600, "targetID": 1})
    else:
        events.extend([position(1, 900), position(2, 900)])
    return observation(events, kill=not damage, fight_id=fight, start=start, has_echo=echo)


class AreaWorkflowTests(unittest.TestCase):
    def test_matching_living_clear_supports_fatal_and_survived_hits_at_the_original_cast(self):
        subject = area_subject()
        clear = area_subject(damage=False, fight=2, start=30_000)
        result = analyse(subject, learn([clear, subject]))
        finding, = result["avoidable_maps"]
        frame, = finding["map_frames"]
        self.assertEqual(frame["time_ms"], 400)
        self.assertEqual([p["hp"] for p in frame["health"]], [100, 100])
        hits = [c["hits"][0] for c in frame["casts"]]
        self.assertEqual([h["calculated"]["time_ms"] for h in hits], [400, 400])
        self.assertEqual([h["time_ms"] for h in hits], [550, 550])
        self.assertEqual([o["after"]["hp"] for o in frame["health_outcomes"]], [0, 40])
        self.assertEqual([bool(h.get("death_event")) for h in hits], [True, False])
        self.assertEqual([bool(h.get("survived")) for h in hits], [False, True])
        self.assertEqual(len(hits[1]["survival_events"]), 2)
        for hit in hits:
            self.assertIn("sample/fight 2/event 4", hit["avoidable_evidence"])
        self.assertEqual([c["shape"] for c in frame["casts"]], [None, None])
        self.assertEqual([d["player"] for d in opening_avoidable_losses([finding], subject["death_events"])], [1])
        earlier = [{"event": 77, "time_ms": 100}, *subject["death_events"]]
        self.assertEqual(opening_avoidable_losses([finding], earlier), [])

    def test_original_hit_survives_without_a_compatible_clear_or_an_exact_footprint(self):
        subject = area_subject()
        other = area_subject(damage=False, fight=2, start=30_000, echo=True)
        frame = analyse(subject, learn([subject, other]))["avoidable_maps"][0]["map_frames"][0]
        self.assertEqual([h["player"] for c in frame["casts"] for h in c["hits"]], [1, 2])
        self.assertFalse(any(h.get("avoidable_evidence") for c in frame["casts"] for h in c["hits"]))

    def test_brief_links_to_the_applied_hit_and_keeps_later_party_damage(self):
        result = {"outcome": "wipe", "summary": "Wipe. Rain killed 3.", "player_names": {1: "Amber Lake", 2: "Brook Hill"},
                  "wipe_sequence": {"kind": "linked_losses", "closing_deaths": 5, "summary": "Rain killed 3.",
                                    "events": [{"first_ms": 8000, "text": "Rain killed 3."}],
                                    "opening_avoidable_losses": [
                                        {"name": "Sliver", "time_ms": 700, "player": 1, "event": 4, "death_ms": 850},
                                        {"name": "Ring", "time_ms": 975, "player": 2, "event": 7, "death_ms": 1150}]}}
        title, lines = pull_brief(result)
        self.assertEqual(title, "Amber & Brook died to avoidable AoEs · Rain killed 3")
        self.assertEqual([(e.time_ms, e.source_event) for e in lines], [(700, 4), (975, 7), (8000, None)])
