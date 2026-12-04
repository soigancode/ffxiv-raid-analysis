import unittest
from copy import deepcopy
from math import dist

from raid_analysis.reporting.contact_replay import contact_replay


def sample(player, at, x, y):
    return {"player": player, "time_ms": at, "position": [x, y], "event": 100 + player}


def frame(at, *, before=(), after=(), ending=()):
    return {"time_ms": at, "radius": None, "players": list(before), "next_positions": list(after),
            "removals": list(ending)}


def finding(frames):
    events = {e for f in frames for e in f["removals"]}
    return {"anchor": {"position": [10, 20]}, "onset_ms": 1000, "speed_per_second": 20,
            "carriers": [{"player": e, "removal_event": e, "excluded": None} for e in sorted(events)],
            "map_frames": frames}


class ContactReplayTests(unittest.TestCase):
    def test_nearest_unambiguous_bearing_can_place_a_cleanse_without_changing_the_radius(self):
        resolving = frame(1500, ending=[1])
        conflict = {"player": 1, "time_ms": 1300, "readings": [
            {"event": 20, "position": [15, 20]}, {"event": 21, "position": [10, 25]}],
            "following": sample(1, 1530, 40, 60)}
        resolving["position_conflicts"] = [conflict]
        # The independent speed of 20 gives radius 10 at 1500. From (10,20)
        # the later reading is in direction (3,4), irrespective of its distance.
        g = finding([frame(1000), resolving])
        compared = deepcopy(g)
        replay = contact_replay(g)[1500]
        self.assertEqual((replay.radius, replay.contacts[1].position, replay.contacts[1].method),
                         (10, (16, 28), "nearest_bearing"))
        self.assertEqual(g, compared)
        del conflict["following"]
        replay = contact_replay(g)[1500]
        self.assertEqual(replay.radius, 10)
        self.assertFalse(replay.contacts)
        self.assertTrue(replay.issue)

    def test_a_damage_receipt_is_an_observation_and_cannot_anchor_expansion(self):
        middle = frame(1200, before=[sample(1, 1200, 30, 20)])
        middle["damage_receipts"] = [{"player": 1, "time_ms": 1200, "event": 101, "position": [30, 20]}]
        replay = contact_replay(finding([frame(1000), middle,
                                         frame(1400, before=[sample(1, 1400, 22, 20)], ending=[1])]))
        # The observed removal fixes radius 12 at 1400; radius at 1200 is 6 even
        # though the player's damage receipt that instant was 20 units from the origin.
        self.assertEqual((replay[1200].radius, replay[1200].contacts), (6, {}))
        self.assertEqual((replay[1400].radius, replay[1400].contacts[1].position), (12, (22, 20)))

    def test_contact_knots_interpolate_in_time_and_older_bearings_stay_on_one_ring(self):
        g = finding([
            frame(900), frame(1000),
            frame(1200, before=[sample(1, 1200, 13, 24)], ending=[1]),  # radius 5, exact
            frame(1300),  # halfway in time between the two measured radii
            frame(1400, before=[sample(2, 1200, 10, 30)], after=[sample(2, 1500, 10, 36)], ending=[2]),
            frame(1500, before=[sample(3, 1250, 4, 28), sample(4, 1000, 10, 2)], ending=[3, 4]),
            frame(1700),
        ])
        unchanged = deepcopy(g)
        by_time = contact_replay(g)
        self.assertIsNone(by_time[900].radius)
        self.assertIsNone(by_time[1700].radius)
        self.assertEqual(by_time[1000].radius, 0)
        self.assertEqual(by_time[1200].contacts[1].position, (13, 24))
        self.assertFalse(by_time[1200].contacts[1].estimated)
        self.assertEqual(by_time[1300].radius, 9.5)
        self.assertEqual(by_time[1400].contacts[2].position, (10, 34))
        self.assertEqual(by_time[1400].contacts[2].method, "interpolated")
        # Beyond the last usable radius, the independently fitted speed adds 2.
        self.assertEqual(by_time[1500].radius, 16)
        self.assertEqual(by_time[1500].contacts[4].position, (10, 4))
        self.assertEqual(by_time[1500].contacts[3].method, "last_bearing")
        for point in by_time[1500].contacts.values():
            self.assertAlmostEqual(dist((10, 20), point.position), 16)
        self.assertEqual(g, unchanged)

    def test_estimated_inversions_preserve_stationary_brackets_and_exact_positions(self):
        g = finding([
            frame(1000),
            frame(1100, before=[sample(1, 1050, 30, 20)], after=[sample(1, 1150, 40, 20)], ending=[1]),
            frame(1200, before=[sample(2, 1150, 10, 26)], after=[sample(2, 1250, 10, 26)], ending=[2]),
            frame(1300, before=[sample(3, 1250, 10, 32)], after=[sample(3, 1310, 10, 20)], ending=[3]),
            frame(1400, before=[sample(4, 1400, 22, 20)], ending=[4]),
        ])
        replay = contact_replay(g)
        self.assertEqual([r.radius for r in replay.values()], [0, 3, 6, 9, 12])
        self.assertEqual(replay[1100].contacts[1].position, (13, 20))
        self.assertEqual(replay[1200].contacts[2].position, (10, 26))
        self.assertEqual(replay[1300].contacts[3].position, (10, 29))

    def test_incompatible_exact_positions_leave_contact_geometry_unresolved(self):
        for second_at in [1200, 1300]:
            with self.subTest(at=second_at):
                a = sample(1, 1200, 20, 20)
                b = sample(2, second_at, 10, 25)
                simultaneous = second_at == 1200
                frames = ([frame(1200, before=[a, b], ending=[1, 2])] if simultaneous else
                          [frame(1200, before=[a], ending=[1]), frame(1300, before=[b], ending=[2])])
                replay = contact_replay(finding(frames))
                self.assertTrue(all(not r.contacts and r.radius is None and r.issue for r in replay.values()))

    def test_exclusions_missing_bearings_and_legacy_frames(self):
        f = frame(1500, before=[sample(1, 900, 10, 20), sample(2, 1500, 28, 20),
                                sample(3, 1500, 24, 20), sample(4, 1200, 7, 24)], ending=[1, 2, 3, 4, 5])
        f.pop("next_positions")
        f["radius"] = 10
        g = finding([frame(950, ending=[6]), f])
        g.pop("speed_per_second")
        g["carriers"][1]["excluded"] = "dispel"
        g["carriers"][2]["contact_status"] = "earlier_inside"
        replay = contact_replay(g)
        self.assertTrue(replay[950].issue)
        self.assertIsNone(replay[950].radius)
        self.assertEqual(set(replay[1500].contacts), {4})
        self.assertEqual(replay[1500].contacts[4].position, (4, 28))
        self.assertEqual(replay[1500].radius, 10)
        self.assertTrue(replay[1500].issue)

    def test_earlier_armed_position_reached_at_its_own_timestamp_abstains(self):
        # An observed removal at radius 10 after 400 ms gives radius 5 at
        # 1200 and 2.5 at 1100, even without a selectable frame at 1100.
        for sample_at, x in [(1200, 15), (1100, 12)]:
            with self.subTest(sample_at=sample_at):
                g = finding([frame(1000), frame(1200, before=[sample(1, sample_at, x, 20)]),
                             frame(1400, before=[sample(1, 1400, 20, 20)], ending=[1])])
                replay = contact_replay(g)
                self.assertTrue(all(r.radius is None and not r.contacts for r in replay.values()))
                self.assertIn("event 101", replay[1400].issue or "")

    def test_interpolated_contact_yields_to_an_active_sample_between_frames(self):
        # A moving carrier's brackets suggest radius 12 at 1200. That would
        # put the front at radius 9 at 1150, past another active carrier at 7.
        g = finding([frame(1000), frame(1151),
                     frame(1200, before=[sample(1, 1100, 20, 20)], after=[sample(1, 1300, 24, 20)], ending=[1]),
                     frame(1400, before=[sample(2, 1400, 26, 20)], ending=[2])])
        g["map_active_positions"] = [sample(2, 1150, 17, 20)]
        original = deepcopy(g)
        replay = contact_replay(g)
        self.assertAlmostEqual(replay[1151].radius or 0, 6.04)
        self.assertEqual(replay[1200].radius, 8)
        self.assertEqual(replay[1200].contacts[1].position, (18, 20))
        self.assertTrue(replay[1200].contacts[1].estimated)
        self.assertEqual(replay[1400].contacts[2].position, (26, 20))
        self.assertFalse(replay[1400].contacts[2].estimated)
        self.assertEqual(g, original)
        g["map_active_positions"][0]["position"] = [15, 20]
        self.assertIn("event 102", contact_replay(g)[1200].issue or "")

    def test_held_centres_warn_only_in_the_selected_frame_while_still_armed(self):
        old = [sample(1, 1100, 14, 20), sample(2, 1100, 10, 24)]
        g = finding([frame(1000), frame(1100, before=old), frame(1200, before=old),
                     frame(1400, before=[sample(1, 1400, 20, 20), sample(2, 1400, 10, 30)], ending=[1, 2]),
                     frame(1500, before=old)])
        replay = contact_replay(g)
        self.assertEqual(replay[1200].radius, 5)
        self.assertEqual((replay[1200].issue or "").count("last known position"), 1)
        self.assertIsNone(replay[1100].issue)
        self.assertIsNone(replay[1400].issue)
        self.assertIsNone(replay[1500].issue)
