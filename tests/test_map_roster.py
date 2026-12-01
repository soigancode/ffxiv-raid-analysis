import re
import unittest
from xml.etree import ElementTree

from raid_analysis.reporting.spatial_report import mechanic_diagram


def readouts(carriers, effects=(), deaths=(), jobs=None, health=(), dead_positions=(), health_outcomes=(),
             extra_frames=()):
    anchor = {"position": [0, 0], "time_ms": 1000, "event": 1, "ability": 5, "source": 9, "name": "Pulse"}
    sample = {"position": [10, 0], "time_ms": 2001, "event": 10, "player": 1}
    frames = [
        {"time_ms": 1000, "radius": None, "casts": [anchor], "players": [], "removals": []},
        {"time_ms": 1500, "radius": 0, "casts": [], "players": [], "removals": []},
        {"time_ms": 2001, "radius": 10, "casts": [], "players": [sample], "removals": [11],
         "health": health, "dead_positions": dead_positions, "health_outcomes": health_outcomes},
        {"time_ms": 2600, "radius": 20, "casts": [], "players": [sample], "removals": [12]},
        {"time_ms": 2700, "radius": None, "casts": [], "players": [sample], "removals": []},
    ]
    for frame in extra_frames:
        frames.append({"radius": None, "casts": [], "players": [], "removals": [], **frame})
    # Inspect the roster at these later times when another mechanic wave resolves.
    wave_times = {2700, *(f["time_ms"] for f in extra_frames)}
    for frame in frames:
        if frame["time_ms"] in wave_times:
            frame["casts"] = [{**anchor, "event": frame["time_ms"] * 2 + i, "time_ms": frame["time_ms"],
                               "instance": i, "position": [i * 20, 0]} for i in (0, 1)]
    frames.sort(key=lambda f: f["time_ms"])
    finding = {"anchor": anchor, "time_ms": 1250, "onset_ms": 1500, "status_name": "Mark",
               "map_frames": frames, "carriers": carriers, "effect_intervals": effects,
               "validation": {"player_timer_competitive": False}}
    result = {"pull": 1, "player_names": {1: "Amber Reed", 2: "Blue Sprig", 3: "Fern Brook"},
              "map_deaths": deaths, "player_jobs": jobs or {}}
    html = mechanic_diagram(finding, result, 0)
    return [ElementTree.fromstring(fragment) for fragment in
            re.findall(r'<div class="map-frame" [^>]+>.*?</details></div>', html)]


def statuses(readout):
    return {int(row.attrib["data-player"]): row.findtext("td[@class='map-status']")
            for row in readout.findall(".//table[@class='map-roster']/tbody/tr[@data-player]")}


def carrier(player, removal_event, **evidence):
    return {"player": player, "removal_event": removal_event, "contact_status": "insufficient_positions", **evidence}


class MapRosterTests(unittest.TestCase):
    def test_roster_follows_observations_from_removal_through_intervening_damage_and_lethal_impact(self):
        resolving = carrier(1, 11, followup={"name": "Surge", "event": 20, "time_ms": 2021})
        before = {"time_ms": 1900, "event": 7, "hp": 8000, "max_hp": 8000,
                  "event_type": "heal", "resource_side": "target"}
        pre_hit = {**before, "event": 24, "time_ms": 2160, "hp": 7800, "event_type": "damage"}
        after = {**pre_hit, "event": 25, "time_ms": 2210, "hp": 0}
        first = {"name": "Surge", "cast_event": 20, "removal_event": 11, "player": 1,
                 "hit_event": 25, "hit_ms": 2210, "before": before, "pre_hit": pre_hit, "after": after,
                 "death_event": 90, "death_ms": 4200}
        second = {"name": "Surge", "cast_event": 20, "removal_event": 11, "player": 2,
                  "hit_event": 26, "hit_ms": 2250, "before": None, "pre_hit": None, "after": None}
        zero = {"time_ms": 2210, "event": 25, "player": 1}
        later = [
            {"time_ms": 2160, "health": [dict(pre_hit, player=1)]},
            {"time_ms": 2210, "health": [dict(after, player=1)], "health_outcomes": [first], "zero_hp": [zero],
             "dead_positions": [{**zero, "position": [15, 5], "zero_ms": 2210, "zero_event": 25}]},
        ]
        views = readouts([resolving], jobs={1: None, 2: None, 3: None}, extra_frames=later,
                         health=[dict(before, player=1), dict(before, player=3, hp=1960)], health_outcomes=[first, second])
        selected = views[2]
        hp = {row.attrib["data-player"]: cell for row in selected.findall(".//tbody/tr")
              for cell in row.findall("td[@class='map-hp']")}
        self.assertEqual(["".join(hp[p].itertext()) for p in ("1", "2", "3")], ["100%", "—", "24.5%"])
        self.assertEqual(hp["1"].get("title"), "Last observed at 0:01.900 · 8,000/8,000 HP · event 7")
        for frame, value, status, crosses in zip(views[2:5], ("100%", "97.5%", "0%"),
                                                 ("Cleansed", "Cleansed", "Dead"), (0, 0, 1), strict=True):
            self.assertEqual(frame.findtext(".//thead/tr/th[@class='map-hp']"), "HP")
            self.assertEqual(frame.findtext(".//tbody/tr[@data-player='1']/td[@class='map-hp']"), value)
            self.assertEqual(statuses(frame)[1], status)
            self.assertEqual(len(frame.findall(".//path[@class='map-dead-cross']")), crosses)

    def test_conflicting_same_time_samples_leave_current_hp_unknown_even_with_an_applied_target_reading(self):
        before = {"hp": 1, "max_hp": 10000, "time_ms": 1800, "event": 6,
                  "event_type": "heal", "resource_side": "target"}
        after = {**before, "hp": 9999, "time_ms": 2001, "event": 12, "event_type": "damage"}
        hit = {"name": "Echo <Test>", "cast_event": 8, "hit_event": 12, "hit_ms": 2001, "player": 1,
               "before": before, "pre_hit": before, "after": after, "after_conflict_events": [12, 13]}
        frame = readouts([carrier(1, 11)], health=[], health_outcomes=[hit])[2]
        cell, = frame.findall(".//tbody/tr/td[@class='map-hp']")
        self.assertEqual("".join(cell.itertext()), "—")
        self.assertIn("No usable HP reading", cell.get("title", ""))

    def test_roster_shows_last_known_hp_with_a_dated_source_for_disagreement(self):
        previous = {"player": 1, "hp": 675, "max_hp": 1000, "time_ms": 1800, "event": 6,
                    "event_type": "heal", "resource_side": "target", "unavailable_ms": 2100,
                    "unavailable_events": [12, 13], "conflicting_hp": True}
        frame = readouts([carrier(1, 11)], extra_frames=[{"time_ms": 2200, "health_last_known": [previous]}])[3]
        cell, = frame.findall(".//tbody/tr/td[@class='map-hp']")
        self.assertEqual(cell.text, "67.5%")
        self.assertIn("Last observed at 0:01.800 · 675/1,000 HP · event 6", cell.get("title", ""))
        self.assertIn("HP readings disagree at 0:02.100 (events 12, 13)", cell.get("title", ""))

    def test_dead_overrides_primary_and_secondary_until_return_to_life(self):
        carriers = [carrier(1, 11, duration_ms=7000), carrier(2, 12, duration_ms=9000)]
        effects = [{"player": 1, "time_ms": 1500, "end_ms": 2600, "event": 21, "name": "Exposure", "duration_ms": 1200}]
        deaths = [{"player": 1, "time_ms": 1500, "event": 9, "end_ms": 2600, "end_event": 16, "end_reason": "positive_hp"},
                  {"player": 2, "time_ms": 2700, "event": 25, "end_ms": None, "end_event": None, "end_reason": None}]
        views = readouts(carriers, effects, deaths)
        self.assertEqual([statuses(view) for view in views], [
            {1: "Not applied", 2: "Not applied"}, {1: "Dead", 2: "8.750 s"},
            {1: "Dead", 2: "8.249 s"}, {1: "Cleansed", 2: "Cleansed"}, {1: "Cleansed", 2: "Dead"}])
        for view in views[1:3]:
            row, = view.findall(".//table/tbody/tr[@data-player='1']")
            self.assertEqual(row.findtext("td[@class='map-hp']"), "0%")
            self.assertIsNone(row.find(".//span[@class='map-effect-timer']"))
            self.assertIn("Amber Reed died · event 9", "".join(view.itertext()))
        self.assertIn("positive HP recorded · event 16", "".join(views[3].itertext()))

    def test_secondary_timers_follow_the_recipient_across_an_early_cleanse_and_refresh(self):
        carriers = [{"player": p, "removal_event": event, "duration_ms": 9500, "contact_status": "bracketed"}
                    for p, event in ((1, 11), (2, 12))]
        first = {"player": 1, "ability": 77, "name": "Exposure <Test>", "duration_ms": 1200,
                 "time_ms": 1500, "end_ms": 2600, "event": 21}
        refresh = {**first, "time_ms": 2600, "end_ms": 2700, "duration_ms": 750, "event": 22}
        views = readouts(carriers, [first, refresh])
        for frame, primary, secondary in zip(views, ("Not applied", "9.250 s", "Cleansed", "Cleansed", "Cleansed"),
                                              (None, "1.200 s", "0.699 s", "0.750 s", None), strict=True):
            self.assertEqual(statuses(frame)[1], primary)
            self.assertEqual(frame.findtext(".//table/thead/tr/th[@class='map-effects']"), "Exposure <Test>")
            row, = frame.findall(".//table/tbody/tr[@data-player='1']")
            self.assertEqual(row.findtext("td/span[@class='map-effect-timer']"), secondary)
            inactive, = frame.findall(".//table/tbody/tr[@data-player='2']/td[@class='map-effects']")
            self.assertEqual(list(inactive), [])

    def test_original_duration_counts_down_until_early_cleanse_with_or_without_a_position(self):
        # Both statuses were applied at 1.250 s. Their nominal ends are 9.270 s
        # and 10.750 s, well after the respective removals at 2.001 and 2.600 s.
        panels = readouts([carrier(1, 11, duration_ms=8020), carrier(2, 12, duration_ms=9500)])
        self.assertEqual([statuses(p) for p in panels], [
            {1: "Not applied", 2: "Not applied"},
            {1: "7.770 s", 2: "9.250 s"},
            {1: "Cleansed", 2: "8.749 s"},
            {1: "Cleansed", 2: "Cleansed"},
            {1: "Cleansed", 2: "Cleansed"},
        ])

    def test_alternative_removals_and_elapsed_timer_without_a_removal(self):
        panels = readouts([
            carrier(1, 11, duration_ms=4000, excluded="dispel"),
            carrier(2, 12, duration_ms=1350, excluded="possible_expiry"),
            carrier(3, None, duration_ms=1000, excluded="censored"),
        ])
        _, active, first, second, later = map(statuses, panels)
        self.assertEqual(active, {1: "3.750 s", 2: "1.100 s", 3: "0.750 s"})
        self.assertEqual(first, {1: "Dispelled", 2: "0.599 s", 3: "0.249 s"})
        for frame in (second, later):
            self.assertEqual(frame, {1: "Dispelled", 2: "Removed", 3: "Timer elapsed"})

    def test_missing_duration_and_refresh_invalidate_only_the_affected_timers(self):
        panels = readouts([
            carrier(1, 11),
            carrier(2, None, duration_ms=9000, excluded="status_changed", timer_uncertain_ms=2001),
            carrier(3, 30, duration_ms=4350, removal_ms=3500),
        ])
        _, active, first, second, later = map(statuses, panels)
        self.assertEqual(active, {1: "Timer unknown", 2: "8.750 s", 3: "4.100 s"})
        self.assertEqual(first, {1: "Cleansed", 2: "Timer unknown", 3: "3.599 s"})
        self.assertEqual(second, {1: "Cleansed", 2: "Timer unknown", 3: "3.000 s"})
        self.assertEqual(later, {1: "Cleansed", 2: "Timer unknown", 3: "2.900 s"})

    def test_long_logged_duration_uses_hours_and_the_confirmed_early_removal(self):
        # At 1.500 s, 3,661.750 s of the original 3,662 s remain.
        panels = readouts([carrier(1, 11, duration_ms=3_662_000)])
        self.assertEqual(statuses(panels[1]), {1: "1h 1m 1s"})
        self.assertEqual(statuses(panels[2]), {1: "Cleansed"})

    def test_invalid_application_duration_stays_unknown_until_the_observed_removal(self):
        for invalid in (True, 0, -1, float("inf"), float("nan")):
            with self.subTest(duration=invalid):
                panels = readouts([carrier(1, 11, duration_ms=invalid)])
                self.assertEqual(statuses(panels[1]), {1: "Timer unknown"})
                self.assertEqual(statuses(panels[2]), {1: "Cleansed"})

    def test_position_and_cast_notes_follow_the_complete_roster(self):
        carriers = [carrier(1, 11), carrier(2, 12)]
        cast, _, first, second, _ = readouts(carriers)
        for readout in (cast, first, second):
            roster, = readout.findall(".//table[@class='map-roster']")
            diagnostics, = readout.findall("div[@class='map-diagnostics map-log-only']")
            self.assertEqual(set(statuses(readout)), {1, 2})
            self.assertEqual([h.text for h in roster.findall("thead/tr/th")], ["Player", "HP", "Mark"])
            self.assertTrue(diagnostics.findall("p[@class='map-note']"))
            figure, = readout.findall("figure[@class='map-arena']")
            self.assertIsNotNone(figure.find("div[@class='map-readout']/table"))
            self.assertEqual(list(figure)[-1].tag, "figcaption")
            self.assertLess(list(readout).index(figure), list(readout).index(diagnostics))
            self.assertIsNone(roster.find(".//p"))
        extent, = cast.findall("div[@class='map-diagnostics map-log-only']/p[@class='map-extent']")
        self.assertIn("AoE reach unknown", extent.text or "")
        positioned, = first.findall(".//table/tbody/tr[@data-player='1']/th/button")
        note, = first.findall(f".//p[@id='{positioned.attrib['aria-describedby']}']")
        self.assertIn("Amber Reed", "".join(note.itertext()))
        self.assertIn("Centre unknown at resolution.", " ".join(second.itertext()))

    def test_party_order_and_health_are_independent_of_who_carried_the_mark(self):
        jobs = {1: "RedMage", 2: "Archer", 3: "Sage", 4: "Beastmaster", 5: "Gladiator", 6: None, 7: "Warrior"}
        health = [dict(player=p, hp=value, max_hp=10000, time_ms=at, event=p + 70,
                       event_type="heal", resource_side="target")
                  for p, value, at in ((1, 9999, 2001), (3, 3456, 1500), (4, 1, 1800), (5, 10000, 2001))]
        effects = [{"player": 3, "time_ms": 2001, "end_ms": 3000, "event": 43, "name": n, "duration_ms": 850}
                   for n in ("Frost", "Wind")]
        view = readouts([carrier(1, 11)], effects, jobs=jobs, health=health)[2]
        rows = view.findall(".//table/tbody/tr")
        self.assertEqual([r.attrib["data-player"] for r in rows], ["5", "7", "3", "4", "2", "1", "6"])
        self.assertEqual([r.attrib["data-role"] for r in rows],
                         ["Tank", "Tank", "Healer", "Melee", "Physical ranged", "Caster", "Unknown role"])
        self.assertEqual([r.findtext("td[@class='map-hp']") for r in rows],
                         ["100%", "—", "34.6%", "<0.1%", "—", ">99.9%", "—"])
        self.assertTrue(all(len(r.findall("td")) == 3 for r in rows))
        self.assertEqual(rows[2].findtext("td[@class='map-status']"), "—")
        hp, = rows[2].findall("td[@class='map-hp']")
        self.assertIn("Last observed at 0:01.500", hp.attrib["title"])
        self.assertEqual([v.text for v in rows[2].findall("td/span[@class='map-effect-timer']")],
                         ["Frost · 0.850 s", "Wind · 0.850 s"])

    def test_dead_row_locates_its_last_position_only_when_known(self):
        deaths = [dict(player=p, time_ms=1500, event=30+p, end_ms=None) for p in (1, 2)]
        position = dict(player=1, position=[5, 3], time_ms=1480, event=18, death_ms=1500, death_event=31)
        view = readouts([carrier(1, 11), carrier(2, 12)], deaths=deaths, dead_positions=[position])[2]
        first, second = view.findall(".//table/tbody/tr")
        button, = first.findall("th/button")
        self.assertTrue(button.attrib["aria-controls"].endswith("-player-1"))
        self.assertIn("Dead · last sampled at 0:01.480", button.attrib["aria-label"])
        self.assertIsNone(second.find("th/button"))
