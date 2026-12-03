import unittest

from raid_analysis import engine
from raid_analysis.mechanics.tower_soakers import usual_soaker
from test_tower_map import fail, hit, observation, wave
from test_tower_radius import point


def covered_pair(at, outer, inner, packet, x=20, mirror=False):
    a, b = wave(at, outer, inner, packet)
    a["sourceResources"] = {"x": x, "y": -80 if mirror else 80}
    b["sourceResources"] = {"x": x, "y": -20 if mirror else 20}
    return [a, b, point(at, outer, (x, a["sourceResources"]["y"])),
            point(at, inner, (x, b["sourceResources"]["y"])), hit(at + 50, outer, a), hit(at + 60, inner, b)]


def pull(n, second, *, suspect=False, prefix=(), clear=True):
    boss = {"timestamp": 300, "type": "damage", "sourceID": 1, "targetID": 13, "amount": 7,
            "targetResources": {"x": 0, "y": 0}}
    boss_samples = [{**boss, "timestamp": at} for at in (1000, 5800)]
    initial = covered_pair(1000, 2, 1, 10)
    if suspect:
        initial.pop(0)
    return observation(n, [boss, *boss_samples, *prefix, *initial, *second],
                       npcs=[{"id": 13, "name": "Warden"}], encounter="Warden", clear=clear)


class TowerSoakerTests(unittest.TestCase):
    def setUp(self):
        self.subject = pull(1, fail(), clear=False)
        self.repeat = pull(2, fail(), clear=False)
        self.safe = pull(3, covered_pair(5800, 1, 2, 30))
        self.mirror = pull(4, covered_pair(5800, 1, 2, 30, x=-20, mirror=True))

    def assignment(self, *peers):
        result = engine.analyse(self.subject, engine.learn([self.subject, self.repeat, *peers]))
        return result["wipe_sequence"]["closing_attack"]["usual_soaker"]

    def test_second_wave_matches_mirrored_outer_tower_and_excludes_other_rosters_and_starts(self):
        extras = [{**self.safe, "fight_id": 88}, {**self.safe, "fight_id": 91, "report_code": "Elsewhere"},
                  {**self.safe, "fight_id": 92, "outcome": "incomplete", "start_epoch_ms": 70},
                  {**self.safe, "fight_id": 93, "has_echo": True}]
        fit = self.assignment(self.safe, self.mirror, *extras)
        self.assertEqual((fit["player"], fit["wave"], fit["position"], fit["observed"], fit["unresolved"]),
                         (1, 2, "outer", 2, 1))
        self.assertEqual([(e["fight_id"], e["same_layout"], e["target"], e["observed"]) for e in fit["examples"]],
                         [(2, True, -1, False), (3, True, 1, True), (4, False, 1, True)])
        self.assertEqual(fit["examples"][1]["hits"], [[1, 14]])
        self.assertEqual(fit["examples"][1]["position"], [20, 80])

    def test_a_swap_blocks_naming_even_with_two_agreeing_soaks(self):
        contrary = pull(5, covered_pair(5800, 2, 1, 30, x=-20, mirror=True))
        fit = self.assignment(self.safe, self.mirror, contrary)
        self.assertIsNone(fit["player"])
        self.assertEqual([e["target"] for e in fit["examples"] if e["observed"]], [1, 1, 2])

    def test_malformed_earlier_wave_or_shifted_ordinal_is_not_a_control(self):
        broken = pull(5, covered_pair(5800, 2, 1, 30), suspect=True)
        shifted = pull(6, covered_pair(11_500, 2, 1, 30))
        fit = self.assignment(self.safe, broken, shifted)
        self.assertEqual((fit["player"], fit["observed"]), (None, 1))
        self.assertEqual([e["fight_id"] for e in fit["examples"]], [2, 3])

    def test_candidate_taking_the_companion_tower_on_the_subject_pull_withholds_a_name(self):
        swapped = fail()
        swapped[1]["targetID"] = swapped[2]["targetID"] = 1
        self.subject = pull(1, swapped, clear=False)
        fit = self.assignment(self.safe, self.mirror)
        self.assertEqual(fit["observed"], 2)
        self.assertIsNone(fit["player"])
        self.assertEqual(fit["subject_companion"]["target"], 1)

    def test_exact_centre_without_a_radius_and_unresolved_other_recipients(self):
        inputs = [self.subject, self.safe, self.mirror]
        knowledge = engine.learn(inputs)
        subject, peers = knowledge["cast_pulls"][0], knowledge["cast_pulls"][1:]
        waves = subject["soak_waves"]
        event = next(t["event"] for w in waves if w["wave"] == 2 for t in w["towers"] if t["target"] == -1)

        def estimate(status, **limits):
            radius = {"status": status, **limits}
            result = usual_soaker(self.subject, event, waves, peers, radius, {})
            assert result is not None
            return result

        self.assertEqual(estimate("limited")["player"], 1)
        self.assertIsNone(estimate("contradicted")["player"])
        suspect = next(t for w in peers[0]["soak_waves"] if w["wave"] == 2 for t in w["towers"] if t["target"] == 1)
        suspect.update(hit_players=None, unresolved=[[2, 22]])
        self.assertEqual(estimate("limited")["observed"], 1)
        self.assertEqual(estimate("conditional", upper=8)["observed"], 2)
        suspect["unresolved"] = []
        self.assertEqual(estimate("conditional", upper=8)["observed"], 1)
        suspect.update(hit_players=1, position=[40, 100])
        self.assertIsNone(estimate("conditional", upper=8)["player"])

    def test_the_usual_soaker_can_be_dead_on_the_subject_pull(self):
        self.subject["map_deaths"].append({"player": 1, "event": 77, "time_ms": 5700, "end_ms": None})
        fit = self.assignment(self.safe, self.mirror)
        self.assertEqual((fit["player"], fit["availability"], fit["availability_sample"]["event"]), (1, "dead", 77))
