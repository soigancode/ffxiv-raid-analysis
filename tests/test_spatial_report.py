import re
import unittest
from html.parser import HTMLParser
from math import hypot
from xml.etree import ElementTree

from raid_analysis.reporting.map_geometry import Circle, disputed_cast_events
from raid_analysis.reporting.spatial_report import diagram_styles, mechanic_diagram


def map_frames(html):
    # Read the sibling frames after the controls, expanding the valueless HTML attribute for XML.
    start = html.index('<div class="map-frame"')
    body = html[start:html.rindex("</details>")].replace(" data-has-outcome ", ' data-has-outcome="" ')
    return ElementTree.fromstring(f"<root>{body}</root>").findall("div[@class='map-frame']")


def only(parent, path):
    child, = parent.findall(path)
    return child


def logged_glyph(mark):
    log_layer = mark.find("g[@class='map-log-only']")
    return mark if log_layer is None else log_layer


class Elements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.controls = []
        self.buttons = []
        self.swatch_colours = {}
        self.panels = {}
        self.executable = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        properties = dict(attrs)
        if tag == "input" and properties.get("type") == "radio":
            self.controls.append(properties)
        if tag == "button":
            self.buttons.append(properties)
        if "map-member" in (properties.get("class") or "").split():
            self.swatch_colours[properties["data-player"]] = properties["style"]
        if properties.get("class") == "map-frame":
            self.panels[properties["id"]] = properties
        if tag == "script" or any(key.startswith("on") for key in properties):
            self.executable.append(tag)


class SpatialReportTests(unittest.TestCase):
    def setUp(self):
        self.result = {"pull": 7, "player_names": {1: "River Vale", 2: "Ash <Test>", 3: "Cloud Fen"},
                       "enemy_names": {4: "Watcher", 9: "Spark"},
                       "player_jobs": {1: "DarkKnight", 2: "DarkKnight"}}
        anchor = {"position": [100, 200], "event": 10, "source": 4, "instance": 1, "name": "Beacon",
                  "ability": 18, "time_ms": 4000}
        samples = [{"position": [130, 200], "time_ms": 4900, "event": 29, "player": 1},
                   {"position": [130, 200], "time_ms": 5000, "event": 32, "player": 2}]
        casts = [{"position": [100, y], "source": 9, "instance": i, "ability": 10, "event": event, "name": "Pulse"}
                 for i, y, event in [(1, 240, 46), (2, 160, 47)]]
        self.frames = [{"time_ms": 4000, "radius": None, "casts": [anchor], "players": [], "removals": []},
                       {"time_ms": 4200, "radius": 0, "casts": [], "players": [], "removals": []},
                       {"time_ms": 5000, "radius": 20, "casts": [], "players": samples, "removals": [30]},
                       {"time_ms": 5500, "radius": 40, "casts": [], "players": [], "removals": [37, 38]},
                       {"time_ms": 6000, "radius": None, "casts": casts, "players": [], "removals": []}]
        self.finding = {"anchor": anchor, "status_name": "Mark", "onset_ms": 4200, "map_frames": self.frames,
                        "validation": {"player_timer_competitive": True},
                        "carriers": [{"player": i, "removal_event": event, "contact_status": "insufficient_positions"}
                                     for i, event in [(1, 30), (2, 37), (3, 38)]]}

    def test_radial_map_uses_nearest_original_and_roster_links_to_its_dot(self):
        removal = self.frames[2]
        self.assertEqual(removal["time_ms"], 5000)
        removal["players"] = [s for s in removal["players"] if s["player"] != 2]
        removal["position_conflicts"] = [{"player": 2, "time_ms": 4700, "readings": [
            {"event": 21, "position": [40, 105]}, {"event": 23, "position": [42, 105]}],
            "following": {"player": 2, "event": 34, "time_ms": 5040, "position": [25, 115]}}]
        panel = map_frames(mechanic_diagram(self.finding, self.result, 0))[2]
        dot = only(panel, ".//g[@data-position='nearest']")
        self.assertEqual((dot.get("data-event"), dot.get("data-time-ms")), ("34", "5040"))
        self.assertIn("40 ms after snapshot", dot.findtext("title", ""))
        shown = only(dot, "g[@class='map-replay-only']/circle[@class='map-dot']")
        original = only(dot, ".//circle[@data-event='34']")
        self.assertEqual((shown.get("cx"), shown.get("cy")), (original.get("cx"), original.get("cy")))
        self.assertEqual({s.get("data-event") for s in dot.findall(".//circle[@class='map-sample-point']")},
                         {"21", "23", "34"})
        self.assertEqual(only(panel, ".//tr[@data-player='2']//button").get("aria-controls"), dot.get("id"))
        removal["dead_positions"] = [{"player": 2, "event": 20, "time_ms": 4500, "position": [44, 104],
                                      "death_event": 24, "death_ms": 4800}]
        panel = map_frames(mechanic_diagram(self.finding, self.result, 0))[2]
        self.assertIsNotNone(only(panel, ".//svg/g[@data-player='2']").find("path[@class='map-dead-cross']"))
        del removal["dead_positions"]
        # A legacy conflict can lack both the original readings and a following
        # coordinate. It cannot supply a dot or a working locate action.
        removal["position_conflicts"] = [{"player": 2, "time_ms": 4700, "events": [21, 23]}]
        panel = map_frames(mechanic_diagram(self.finding, self.result, 0))[2]
        self.assertIsNone(panel.find(".//svg/g[@data-player='2']"))
        self.assertIsNone(panel.find(".//tr[@data-player='2']//button"))

    def test_common_equal_axis_scale_and_coincident_samples(self):
        html = mechanic_diagram(self.finding, self.result, 0)
        maps = [ElementTree.fromstring(svg) for svg in re.findall(r"<svg .*?</svg>", html)]
        first, onset, early, late, wave = maps
        self.assertIsNone(first.find("circle[@class='map-front map-log-only']"))
        self.assertEqual(float(only(onset, "circle[@class='map-front map-log-only']").attrib["r"]), 0)
        ring = only(early, "circle[@class='map-front map-log-only']").attrib
        centre_x, centre_y, radius = (float(ring[k]) for k in ("cx", "cy", "r"))
        self.assertAlmostEqual(float(only(late, "circle[@class='map-front map-log-only']").attrib["r"]), 2 * radius)
        marks = early.findall("g[@data-player]")
        self.assertEqual([g.attrib["data-time-ms"] for g in marks], ["5000", "4900"])
        for g in marks:
            point = only(logged_glyph(g), "circle[@class='map-dot']").attrib
            self.assertAlmostEqual(float(point["cx"]) - centre_x, radius * 1.5)
            self.assertEqual(float(point["cy"]), centre_y)
            self.assertIsNone(g.find("text"))
            self.assertIsNone(g.find("path"))
        self.assertEqual([g.attrib["class"] for g in marks], ["map-player", "map-player ending"])
        self.assertIsNone(marks[0].find("circle[@class='map-halo']"))
        halo = only(logged_glyph(marks[1]), "circle[@class='map-halo']").attrib
        self.assertGreater(float(halo["r"]), float(only(logged_glyph(marks[1]), "circle[@class='map-dot']").attrib["r"]))
        self.assertEqual(marks[0].attrib["style"], marks[1].attrib["style"])
        buttons = Elements(html).buttons
        self.assertEqual({b["aria-controls"] for b in buttons}, {g.attrib["id"] for g in marks})
        self.assertEqual({b["aria-label"] for b in buttons},
                         {"Locate River Vale · Dark Knight · last sampled at 0:04.900 · debuff ended",
                          "Locate Ash <Test> · Dark Knight · updated at 0:05.000"})
        self.assertIsNone(wave.find("circle[@class='map-front map-log-only']"))
        self.assertEqual(wave.findall("g[@data-player]"), [])
        dots = wave.findall("g[@class='map-cast']")
        self.assertEqual([g.attrib["data-event"] for g in dots], ["46", "47"])
        for sign, g in zip((1, -1), dots):
            x, y = map(float, g.attrib["transform"].removeprefix("translate(").removesuffix(")").split())
            self.assertEqual(x, centre_x)
            self.assertAlmostEqual(y - centre_y, sign * radius * 2)
        self.assertIn("First contact is unresolved.", html)
        self.assertIn("Player timing also fits.", html)
        self.assertIn("No usable position sample for Cloud Fen.", html)
        self.assertIn("Estimated start of expansion.", html)
        self.assertEqual(dots[1].get("data-source"), "9")

    def test_event_alerts_require_a_lethal_packet_a_new_death_or_an_evidenced_early_resolution(self):
        self.result["overlaps"] = [{
            "first_ms": 4980, "second_ms": 5510, "second_cast_event": 39, "second_carrier": 2,
            "name": "Blast", "status": "Exposure", "players": [1], "clears": [{"gap_ms": 1250}],
            "carrier_removals": [{"player": 1}, {"player": 2, "time_ms": 5500, "event": 37,
                                  "active_effect": {"time_ms": 5000, "name": "Exposure"}}]}]
        self.frames[0]["casts"][0].update(hit_players=1, hits=[{"player": 1, "event": 12}])
        self.frames[-1]["casts"][0].update(hit_players=1, hits=[{"player": 2, "event": 51, "death_event": 67}])
        zero = {"player": 2, "event": 51, "time_ms": 6090}
        self.frames.extend([
            {"time_ms": 6090, "casts": [], "radius": None, "players": [], "removals": [], "zero_hp": [zero],
             "deaths": [{"player": 2, "event": 67, "time_ms": 6750, "zero_event": 51}]},
            {"time_ms": 6200, "casts": [], "radius": None, "players": [], "removals": [], "zero_hp": [zero],
             "deaths": [{"player": 3, "event": 60, "time_ms": 6200}]},
            {"time_ms": 6500, "casts": [], "radius": None, "players": [], "removals": [],
             "zero_hp": [zero, {"player": 1, "event": 63, "time_ms": 6500}]},
        ])
        for frame in self.frames[-3:]:
            # A wave at the observation time makes the frame selectable independently of damage.
            frame["casts"] = [{**c, "hits": [], "hit_players": 0, "event": frame["time_ms"] + i}
                              for i, c in enumerate(self.frames[4]["casts"])]

        def marked():
            html = mechanic_diagram(self.finding, self.result, 0)
            return {c["aria-label"] for label in re.findall(r'<label title="[^"]*"><input type="radio".*?</label>', html)
                    if 'class="map-warning-mark"' in label for c in Elements(label).controls}

        early = '0:05.500 · Mark ended too early on Ash <Test>. Mark ended on Cloud Fen.'
        expected = {early, '0:06.000 · Spark · Pulse ×2 resolved · At least 1 hit on Ash <Test> (lethal).',
                    '0:06.090 · Spark · Pulse ×2 resolved · 0 player hits. Dead · Ash <Test>.',
                    '0:06.200 · Spark · Pulse ×2 resolved · 0 player hits. Dead · Cloud Fen.'}
        self.assertEqual(marked(), expected)
        overlap, = self.result["overlaps"]
        self.result["overlaps"].append({**overlap, "second_carrier": 3})
        self.assertEqual(marked(), expected - {early})
        self.result["overlaps"] = [{**overlap, "clears": [{"gap_ms": 530}]}]
        self.assertEqual(marked(), expected - {early})

    def test_unmapped_loss_is_shown_once_under_its_player_without_flagging_the_later_cast(self):
        def loss_frame(at, loss):
            return {"time_ms": at, "radius": None, "casts": [], "players": [], "removals": [], "deaths": [loss]}

        self.frames[3:3] = [
            loss_frame(5200, {"player": 1, "event": 50, "time_ms": 5200}),
            loss_frame(5300, {"player": 2, "event": 53, "time_ms": 5300, "killing_name": "Brand"}),
            loss_frame(5350, {"player": 3, "event": 55, "time_ms": 5350,
                              "lethal_hit": {"event": 51, "time_ms": 5250, "name": "Flame <III>"}}),
        ]
        html = mechanic_diagram(self.finding, self.result, 0)
        notes = re.findall(r'<tr class="map-death-note".*?</tr>', html)
        rows = [ElementTree.fromstring(row) for row in notes]
        self.assertEqual([(r.get("data-for-player"), r.get("data-death-event"), "".join(r.itertext())) for r in rows],
                         [("1", "50", "0:05.200 Death · cause unrecorded"), ("2", "53", "0:05.300 Death · Brand"),
                          ("3", "55", "0:05.250 Flame <III> · lethal hit")])
        for r in rows:
            self.assertEqual(only(r, "td").get("headers"), f'map-7-0-frame-6-member-{r.get("data-for-player")}')
        self.assertNotIn('class="map-warning-mark"', html)
        # A cast already reporting this exact death makes the extra note redundant.
        self.frames[0]["casts"][0]["hits"] = [{"event": 32, "player": 1, "death_event": 50}]
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertNotIn('class="map-death-note" data-for-player="1"', html)

    def test_cross_shares_both_views_and_scale_includes_the_recorded_death_position(self):
        self.result["map_deaths"] = [{"player": 1, "event": 51, "time_ms": 5200, "end_ms": None}]
        for frame in self.frames[-2:]:
            frame["dead_positions"] = [{"player": 1, "position": [300, 200], "event": 50,
                                        "time_ms": 5150, "death_event": 51, "death_ms": 5200}]
        html = mechanic_diagram(self.finding, self.result, 0)
        plots = [ElementTree.fromstring(svg) for svg in re.findall(r"<svg .*?</svg>", html)]
        for plot in plots[-2:]:
            cross = only(plot, "g[@data-player='1']")
            self.assertEqual(cross.get("class"), "map-player dead")
            self.assertEqual(cross.get("style"), "--job-colour:#d126cc")
            self.assertEqual(cross.get("transform"), "translate(294.00 160.00)")
            self.assertEqual((cross.get("data-event"), cross.get("data-death-event")), ("50", "51"))
            self.assertIsNotNone(cross.find("./path[@class='map-dead-cross']"))
            self.assertFalse(cross.findall(".//circle"))
            self.assertEqual(cross.findtext("title"),
                             "River Vale · Dark Knight · Dead · death recorded at 0:05.200 · last sampled at 0:05.150")
        self.assertIn('<span class="dead-key">Dead</span>', html)

    def test_zero_onset_at_a_milestone_shows_the_measured_state_before_death(self):
        readings = [dict(player=p, time_ms=5050, event=41+p) for p in (1, 2)]
        frame = {"time_ms": 5050, "radius": 21, "casts": [], "players": [], "removals": [],
                 "zero_hp": readings, "dead_positions": [
                     {"player": 1, "event": 42, "time_ms": 5050, "position": [130, 195],
                      "zero_event": 42, "zero_ms": 5050}],
                 "health": [dict(**r, hp=0, max_hp=200, resource_side="target", event_type="damage")
                            for r in readings]}
        self.frames.insert(3, frame)
        self.finding["onset_ms"] = 5050
        self.frames[4]["health"] = [{"player": 2, "time_ms": 5500, "event": 45, "hp": 120, "max_hp": 200,
                                    "resource_side": "target", "event_type": "heal"}]
        self.result["map_deaths"] = [{"player": 1, "event": 44, "time_ms": 5100, "end_ms": None}]
        html = mechanic_diagram(self.finding, self.result, 0, focus_event=30)
        self.assertNotIn("Other casts", html)
        self.assertEqual(sum(p["data-time-ms"] == "5050" for p in Elements(html).panels.values()), 1)
        self.assertIn("Dead · River Vale, Ash &lt;Test&gt; (measured HP only).", html)
        controls = [c for c in Elements(html).controls if c["class"] == "map-time"]
        selected, = (c for c in controls if "checked" in c)
        self.assertEqual(selected["value"], "2")
        plots = [ElementTree.fromstring(svg) for svg in re.findall(r"<svg .*?</svg>", html)]
        cross = only(plots[2], "g[@data-player='1']")
        self.assertEqual(cross.get("data-zero-event"), "42")
        self.assertIsNone(cross.get("data-death-event"))
        self.assertIn("Dead · measured zero HP at 0:05.050", cross.findtext("title", ""))
        self.assertIsNotNone(cross.find("./path[@class='map-dead-cross']"))
        readout = html.split('data-index="3" data-time-ms="5050">', 1)[1].split('class="map-frame"', 1)[0]
        self.assertEqual(readout.count('class="map-status">Dead</td>'), 2)
        self.assertIn('title="Dead · Recorded at 0:05.050 · 0/200 HP · event 42"', readout)
        self.assertNotIn("event 44", readout)
        later = html.split('data-index="4" data-time-ms="5500">', 1)[1].split('class="map-frame"', 1)[0]
        roster_html, = re.findall(r'<table class="map-roster".*?</table>', later)
        roster = ElementTree.fromstring(roster_html)
        self.assertEqual(roster.findtext(".//tr[@data-player='1']/td[@class='map-status']"), "Dead")
        confirmed_hp = only(roster, ".//tr[@data-player='1']/td[@class='map-hp']")
        self.assertEqual(confirmed_hp.get("title"), "Dead · death recorded at 0:05.100 · event 44")
        self.assertEqual(roster.findtext(".//tr[@data-player='2']/td[@class='map-status']"), "Cleansed")
        self.assertEqual(roster.findtext(".//tr[@data-player='2']/td[@class='map-hp']"), "60%")

    def test_job_colours_match_the_named_roster_and_distinguish_jobs(self):
        self.result["player_jobs"][2] = "Sage"
        html = mechanic_diagram(self.finding, self.result, 0)
        plot = next(ElementTree.fromstring(svg) for svg in re.findall(r"<svg .*?</svg>", html)
                    if "map-player" in svg)
        swatches = Elements(html).swatch_colours
        self.assertNotEqual(swatches["1"], swatches["2"])
        for marker in plot.findall("g[@data-player]"):
            self.assertEqual(marker.attrib["style"], swatches[marker.attrib["data-player"]])
        fresh = only(plot, "g[@data-player='2']/circle[@class='map-dot']")
        resolving = only(plot, "g[@data-player='1']")
        for layer in ("map-log-only", "map-replay-only"):
            glyph = only(resolving, f"g[@class='{layer}']")
            halo, dot = glyph.findall("circle")
            self.assertEqual((halo.get("class"), dot.get("class")), ("map-halo", "map-dot"))
            self.assertEqual(dot.get("r"), fresh.get("r"))
            self.assertEqual((halo.get("cx"), halo.get("cy")), (dot.get("cx"), dot.get("cy")))
            self.assertGreater(float(halo.attrib["r"]), float(dot.attrib["r"]))
        self.assertIn("Unknown job", html)

    def test_compares_each_resolving_centre_with_the_same_edge(self):
        frame = self.frames[2]
        frame["removals"] = [30, 37, 38]
        # Distances from (100, 200) are 50 and 10 on opposite rays; the front is at 20.
        for sample, position in zip(frame["players"], [[130, 240], [94, 192]]):
            sample.update(time_ms=5000, position=position)
        html = mechanic_diagram(self.finding, self.result, 0)
        svg = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[2])
        ring = only(svg, "circle[@class='map-front map-log-only']").attrib
        radius = float(ring["r"])
        self.assertIn("≈30 log units outside the estimated edge.", html)
        self.assertIn("≈10 log units inside the estimated edge.", html)
        self.assertIn("Centre unknown at resolution.", html)
        for player, sign in [(1, 1), (2, -1)]:
            with self.subTest(player=player):
                mark = logged_glyph(only(svg, f"g[@data-player='{player}']"))
                gap = only(mark, "line[@class='map-gap']").attrib
                dot = only(mark, "circle[@class='map-dot']").attrib
                self.assertEqual((gap["x2"], gap["y2"]), (dot["cx"], dot["cy"]))
                self.assertEqual(mark[-1].get("class"), "map-dot")
                self.assertAlmostEqual(float(gap["x1"]), 160 + sign * 0.6 * radius, delta=0.011)
                self.assertAlmostEqual(float(gap["y1"]), 160 + sign * 0.8 * radius, delta=0.011)

    def test_resolution_separates_older_samples_and_unavailable_geometry(self):
        frame = self.frames[2]
        sample = frame["players"][0]
        for radius, at, position, reading in [
            (20, 4900, [130, 200], "Last centre sample 100 ms earlier."),
            (None, 5000, [130, 200], "Centre sampled at resolution."),
            (20, 5000, [100, 180], "Sampled centre on the estimated edge."),
            (20, 5000, [100, 200], "≈20 log units inside the estimated edge."),
        ]:
            with self.subTest(radius=radius, at=at, position=position):
                frame["radius"] = radius
                sample.update(time_ms=at, position=position)
                html = mechanic_diagram(self.finding, self.result, 0)
                svg = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[2])
                self.assertIsNone(svg.find(".//line[@class='map-gap']"))
                mark = only(svg, "g[@data-player='1']")
                self.assertIsNotNone(logged_glyph(mark).find("circle[@class='map-dot']"))
                self.assertIn(reading, html)

    def test_native_controls_focus_the_linked_event_and_remain_unique_across_occurrences(self):
        self.result["player_names"][1] = 'River</title><script>alert(1)</script>'
        default = mechanic_diagram(self.finding, self.result, 0)
        focused = mechanic_diagram(self.finding, self.result, 1, focus_event=38)
        dom = Elements(default + focused)
        self.assertEqual(dom.executable, [])
        self.assertNotIn("Ash <Test>", focused)
        self.assertIn("Ash &lt;Test&gt;", focused)
        self.assertEqual(len(dom.panels), 10)
        self.assertEqual({r["name"] for r in dom.controls}, {"map-7-0-time", "map-7-1-time"})
        self.assertEqual({r["aria-controls"] for r in dom.controls}, set(dom.panels))
        times = [dom.panels[r["aria-controls"]]["data-time-ms"] for r in dom.controls if "checked" in r]
        self.assertEqual(times, ["4000", "5500"])
        self.assertIn("<span>Spark ×2</span>", focused)
        self.assertIn("Spark · Pulse ×2", dom.controls[-1]["aria-label"])
        styles = diagram_styles([{"radial_findings": [self.finding, self.finding]}])
        self.assertEqual(styles.count("display: grid"), 5)
        for r in dom.controls:
            self.assertIn(f'.map-time[value="{r["value"]}"]:checked', styles)
        self.assertEqual(mechanic_diagram({}, self.result, 0), "")
        self.assertEqual(diagram_styles([{}]), "")

    def test_named_steps_group_milestones_and_omit_incidental_casts_unless_a_callout_targets_them(self):
        self.finding["onset_ms"] = 4000
        del self.frames[1]
        self.frames.append({"time_ms": 6500, "radius": None, "casts": [{**self.frames[-1]["casts"][0], "event": 52}],
                            "players": [], "removals": []})
        self.result["player_names"][3] = "Ash Lake"
        html = mechanic_diagram(self.finding, self.result, 0)
        steps = html.split('</fieldset>', 1)[0]
        self.assertEqual(steps.count('class="map-time"'), 4)
        self.assertIn("<span>Beacon · Circle start (est.)</span>", steps)
        self.assertIn("<span>River</span>", steps)
        self.assertIn("<span>Ash &lt;Test&gt; &amp; Ash Lake</span>", steps)
        self.assertIn("<span>Spark ×2</span>", steps)
        self.assertNotIn("<span>0:06.500</span>", steps)
        self.assertNotIn('data-time-ms="6500"', html)
        self.assertNotIn('class="map-extra"', html)
        linked = mechanic_diagram(self.finding, self.result, 0, focus_event=52, callouts=frozenset({(6500, 52)}))
        dom = Elements(linked)
        selected, = (c for c in dom.controls if "checked" in c)
        self.assertEqual(dom.panels[selected["aria-controls"]]["data-time-ms"], "6500")
        self.assertIn("<span>Pulse</span>", linked)

    def test_wave_label_counts_distinct_instances_of_one_ability(self):
        casts = self.frames[-1]["casts"]
        casts.extend([{**casts[0], "event": 60}, {**casts[0], "event": 61, "instance": None},
                      {**casts[0], "event": 62, "ability": 72, "instance": 3}])
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertIn("<span>Spark ×2</span>", html)
        self.assertNotIn("Spark ×5", html)

    def test_open_replay_passes_through_the_centre_and_keeps_original_sample(self):
        html = mechanic_diagram(self.finding, self.result, 0, focus_event=30)
        self.assertIn('class="mechanic-diagram" open', html)
        self.assertIn('<input type="checkbox"> Show log positions', html)
        svg = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[2])
        ring = only(svg, "circle[@class='map-front map-replay-only']").attrib
        marker = only(svg, "g[@data-player='1']")
        contact = only(marker, "g[@data-contact='last_bearing']/circle[@class='map-dot']").attrib
        logged = only(logged_glyph(marker), "circle[@class='map-dot']").attrib
        self.assertAlmostEqual(hypot(float(contact["cx"]) - 160, float(contact["cy"]) - 160),
                               float(ring["r"]), delta=0.02)
        self.assertNotEqual(contact["cx"], logged["cx"])
        self.assertEqual(marker.attrib["data-time-ms"], "4900")
        self.assertIn("estimated along last known direction", html)
        selected, = (c for c in Elements(html).controls if "checked" in c)
        self.assertEqual(selected["aria-controls"], "map-7-0-frame-2")

    def test_hit_reach_is_scaled_at_each_cast_origin_and_unknown_extents_stay_unknown(self):
        self.assertNotIn('class="map-reach-switch"', mechanic_diagram(self.finding, self.result, 0))
        foot = {"observed_reach": 60, "hit_count": 5, "pull_count": 3, "evidence": ["Trial/fight 1/event 21"]}
        self.frames[0]["casts"][0]["footprint"] = foot
        self.frames[-1]["casts"][0]["footprint"] = {**foot, "observed_reach": 30}
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertNotIn('class="map-reach-switch"', html)
        self.assertIn("Cast AoE estimate", html)
        start, _, _, _, wave = [ElementTree.fromstring(svg) for svg in re.findall(r"<svg .*?</svg>", html)]
        disk = only(start, "circle[@class='map-aoe anchor-aoe']").attrib
        add = only(wave, "circle[@class='map-aoe']").attrib
        self.assertEqual((disk["cx"], disk["cy"]), ("160.00", "160.00"))
        # Largest extent is 40 units from the boss to the add plus 30 units of reach.
        self.assertAlmostEqual(float(disk["r"]), 134 * 60 / 70, delta=0.01)
        self.assertAlmostEqual(float(add["r"]), 134 * 30 / 70, delta=0.01)
        self.assertAlmostEqual(float(add["cy"]), 160 + 134 * 40 / 70, delta=0.01)
        self.assertEqual(add["data-event"], "46")
        self.assertIn("Pulse · AoE reach unknown", html)

    def test_sequence_viewport_fits_the_outer_rims_and_ignores_undisplayed_positions(self):
        wave = self.frames[-1]
        for cast, x in zip(wave["casts"], (50, 180), strict=True):
            cast.update(position=[x, 200], hit_players=0, hits=[], footprint={
                "observed_reach": None, "evidence": [], "display_basis": "stationary_candidate",
                "stationary": {"lower": 6, "upper": 35, "status": "limited", "hit_pulls": 2, "miss_pulls": 2,
                               "holdout_tests": 4, "holdout_errors": 0, "holdout_ambiguous": 0, "evidence": []}})
        wave["players"] = [{"player": 1, "position": [50, 200], "time_ms": 6000, "event": 58}]

        def plots():
            return [ElementTree.fromstring(s) for s in re.findall(r"<svg .*?</svg>",
                    mechanic_diagram(self.finding, self.result, 0))]

        maps = plots()
        view = maps[-1].attrib["viewBox"]
        self.assertTrue(all(plot.attrib["viewBox"] == view for plot in maps))
        left, top, size, height = map(float, view.split())
        self.assertEqual(size, height)
        first, last = maps[-1].findall("circle[@class='map-aoe-band']")
        west = float(first.attrib["cx"]) - float(first.attrib["data-outer-r"])
        east = float(last.attrib["cx"]) + float(last.attrib["data-outer-r"])
        self.assertTrue(left < west < east < left + size)
        self.assertGreater((east - west) / size, .95)
        self.assertTrue(top < float(first.attrib["cy"]) - float(first.attrib["data-outer-r"]))
        wave["next_positions"] = [{"player": 1, "position": [65000, 200], "time_ms": 6010, "event": 61}]
        hidden = {"time_ms": 6100, "radius": None, "casts": [], "removals": [],
                  "players": [{"player": 1, "position": [30000, 40000], "time_ms": 6100, "event": 70}]}
        self.frames.append(hidden)
        # A cast-time measurement doesn't draw a chord to the next reading.
        # An application-only frame also adds no drawing to either map view.
        self.assertEqual([p.attrib["viewBox"] for p in plots()], [view] * len(maps))
        self.assertEqual(disputed_cast_events(self.finding), {46})

    def test_wave_conflicts_are_per_cast_and_use_the_visible_living_centres_in_each_view(self):
        wave = self.frames[-1]
        foot = {"observed_reach": 20, "hit_count": 4, "pull_count": 2, "evidence": []}
        first, second = wave["casts"]
        first.update(footprint=foot, hit_players=0, hits=[])
        second.update(footprint=foot, hit_players=1, hits=[{"player": 2, "event": 77}])
        wave["players"] = [{"player": 1, "time_ms": 5500, "position": [100, 240], "event": 33},
                           {"player": 2, "time_ms": 6000, "position": [100, 240], "event": 47}]
        wave["next_positions"] = [{"player": 1, "time_ms": 6500, "position": [100, 80], "event": 61}]
        wave["dead_positions"] = [{"player": 3, "time_ms": 5480, "position": [100, 160], "event": 19,
                                   "death_ms": 5500, "death_event": 32}]
        html = mechanic_diagram(self.finding, self.result, 0)
        warning = ElementTree.fromstring(re.findall(r'<aside class="map-warning".*?</aside>', html)[-1])
        self.assertEqual([(x.get("data-cast-event"), x.text) for x in warning.findall("ul/li[@data-cast-event]")], [
            ("46", "Replay · Pulse #1 · No hit · cast-time sample inside · Ash <Test>."),
            ("46", "Last sample · Pulse #1 · No hit · cast-time sample inside · Ash <Test>. No hit · estimate inside · River."),
            ("47", "Replay · Pulse #2 · No hit · estimate inside · River. Hit · cast-time sample outside · Ash <Test>."),
            ("47", "Last sample · Pulse #2 · Hit · cast-time sample outside · Ash <Test>.")])
        self.assertEqual(disputed_cast_events(self.finding), {46, 47})
        self.assertGreater(html.index('<aside class="map-warning"'), html.rindex('<table class="map-roster"'))
        self.assertGreater(html.index('<aside class="map-warning"'), html.rindex('<div class="map-diagnostics map-log-only">'))
        self.assertNotIn('class="map-warning-mark"', html)
        self.assertNotIn('class="map-avoidable-mark"', html)
        svg = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[-1])
        first_dot = only(svg, "g[@data-player='1']")
        self.assertEqual(only(first_dot, ".//circle[@data-side='before']").get("data-cast-events"), "46")
        self.assertEqual(only(first_dot, "g[@class='map-log-only']/rect").get("data-cast-events"), "47")
        self.assertEqual(only(svg, "g[@data-player='2']/g[@class='map-log-only']/rect").get("data-cast-events"), "46 47")
        self.assertIsNone(svg.find("g[@data-player='3']/rect"))
        estimate = only(first_dot, "g[@class='map-log-only']")
        reference = only(first_dot, "g[@data-position='sample-only']")
        self.assertEqual((reference.get("data-event"), reference.get("data-time-ms")), ("33", "5500"))
        self.assertEqual(only(reference, "circle[@class='map-dot']").get("cy"),
                         only(estimate, "circle[@data-side='before']").get("cy"))
        self.assertIsNone(estimate.find("circle[@class='map-dot']"))
        self.assertEqual(only(estimate, "rect").get("data-kind"), "estimate")
        observed = only(svg, "g[@data-player='2']")
        self.assertIsNotNone(observed.find("circle[@class='map-dot']"))
        self.assertEqual(only(observed, "g[@class='map-log-only']/rect").get("data-kind"), "observed")
        endpoints = estimate.findall("circle[@class='map-sample-point']")
        self.assertEqual([(p.get("data-event"), p.get("data-time-ms")) for p in endpoints],
                         [("33", "5500"), ("61", "6500")])
        # The samples are 160 log units apart. The wave's first cast sits on
        # the first sample, with a radius of 20. Both samples fit the viewport.
        cast = only(svg, "circle[@data-event='46']")
        start, end = (float(p.attrib["cy"]) for p in endpoints)
        self.assertEqual(start, float(cast.attrib["cy"]))
        self.assertAlmostEqual(start - end, 8 * float(cast.attrib["r"]), delta=.05)
        _, top, _, height = map(float, svg.attrib["viewBox"].split())
        self.assertLess(top, end - 3)
        self.assertGreater(top + height, start + 3)
        chord = only(estimate, "line")
        self.assertEqual([float(chord.attrib[k]) for k in ("y1", "y2")], [start, end])
        self.assertAlmostEqual(float(only(estimate, "rect").attrib["y"]) + 6, (start + end) / 2, delta=.01)
        caption = ElementTree.fromstring(re.findall(r"<figcaption>.*?</figcaption>", html)[-1])
        self.assertEqual(caption.findtext("p[@class='map-geometry-note']"), "AoE estimate differs from a cast-time sample.")
        self.assertIn("Sample only · River (500 ms before snapshot)", "".join(caption.itertext()))

        # A partial packet supports a positive recipient but cannot prove a miss.
        first.update(hit_players=None)
        second.update(hit_players=None)
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertEqual(disputed_cast_events(self.finding), {47})
        warning = ElementTree.fromstring(re.findall(r'<aside class="map-warning".*?</aside>', html)[-1])
        self.assertEqual([x.text for x in warning.findall("ul/li")],
                         ["Pulse #2 · Hit · cast-time sample outside · Ash <Test>."])

    def test_straight_segment_with_both_endpoints_inside_cannot_recover_a_dodge(self):
        frame = self.frames[0]
        cast, = frame["casts"]
        cast.update(hit_players=0, hits=[], footprint={
            "observed_reach": 10, "hit_count": 4, "pull_count": 2, "evidence": []})
        frame["players"] = [{"player": 1, "position": [92, 200], "time_ms": 3200, "event": 5}]
        frame["next_positions"] = [{"player": 1, "position": [100, 206], "time_ms": 4500, "event": 15}]
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertIn("both samples inside the core · River (1.300 s apart)", html)
        # A calculated target without confirmed application prevents treating absence as a miss.
        cast["hit_players"] = None
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertNotIn("both samples inside the core", html)
        self.assertNotIn('data-kind="estimate"', html)

    def test_possible_dodge_keeps_the_original_estimate_and_measured_coordinates_fixed(self):
        self.result["enemy_names"][21] = "Watcher"
        frame = self.frames[0]
        cast, = frame["casts"]
        cast.update(hit_players=0, hits=[], footprint={
            "observed_reach": None, "evidence": [], "display_basis": "stationary",
            "stationary": {"lower": 6, "upper": 10, "status": "supported", "hit_pulls": 2, "miss_pulls": 2,
                           "holdout_tests": 4, "holdout_errors": 0, "holdout_ambiguous": 0, "evidence": []}})
        self.frames[-2]["radius"] = 134  # one raw coordinate unit per SVG unit
        frame["players"] = [{"player": 1, "position": [102, 204], "time_ms": 3900, "event": 5}]
        frame["next_positions"] = [{"player": 1, "position": [104, 204], "time_ms": 4100, "event": 15}]
        html = mechanic_diagram(self.finding, self.result, 0)
        caption = ElementTree.fromstring(re.findall(r"<figcaption>.*?</figcaption>", html)[0])
        keys = {s.get("class"): s.text for s in caption.findall("div/span")}
        self.assertEqual(keys["origin-key"], "Watcher")
        self.assertIn("Watcher (actor 4) · Beacon at 0:04.000", html)
        self.assertEqual(keys["aoe-key"], "AoE estimate")
        self.assertEqual(keys["dodge-key"], "Possible dodge · River")
        self.assertEqual(keys["map-log-only sample-line-key"], "Between samples")
        self.assertEqual(keys["map-log-only dodge-line-key"], "Estimate to dodge")
        self.assertEqual(keys["disputed-key map-log-only"], "Position mismatch")
        self.assertNotIn("dead-key", keys)
        self.assertNotIn("map-packet-key", keys)
        self.assertEqual(caption.findtext("p"), "Estimated positions differ from the recorded cast outcome.")
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[0])
        marker = only(plot, "g[@data-player='1']")
        evidence = only(marker, "g[@class='map-log-only']")
        self.assertEqual([child.tag for child in marker], ["title", "g", "g"])
        square = only(evidence, "rect")
        self.assertEqual((float(square.attrib["x"]) + 6, float(square.attrib["y"]) + 6), (163, 164))
        example = only(marker, "g[@class='map-clearance-point']")
        self.assertEqual(example.get("data-cast-events"), "10")
        self.assertIn("possible dodge", example.findtext("title", ""))
        dot = only(example, "circle[@class='map-dot']")
        self.assertEqual((dot.get("cx"), dot.get("cy"), dot.get("r")), ("166.00", "168.00", "4.8"))
        roster_label, = (b["aria-label"] for b in Elements(html).buttons if b.get("aria-controls") == marker.get("id"))
        self.assertIn("possible dodge", roster_label)
        self.assertEqual([p.get("data-event") for p in evidence.findall("circle")], ["5", "15"])
        link = only(evidence, "line[@class='map-clearance-line']")
        self.assertEqual([link.get(k) for k in ("x1", "y1", "x2", "y2")], ["163.00", "164.00", "166.00", "168.00"])
        # If only the last-known centre conflicts, its illustration belongs to
        # the log view. The default keeps the interpolated centre at (109,204).
        frame["next_positions"][0]["position"] = [116, 204]
        html = mechanic_diagram(self.finding, self.result, 0)
        caption = ElementTree.fromstring(re.findall(r"<figcaption>.*?</figcaption>", html)[0])
        self.assertEqual(caption.findtext("p"), "Earlier samples differ from the recorded cast outcome.")
        self.assertEqual(caption.findtext("div/span[@class='dodge-key map-log-only']"), "Possible dodge · River")
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[0])
        marker = only(plot, "g[@data-player='1']")
        self.assertIsNone(marker.find("g[@class='map-clearance-point']"))
        placed = only(marker, "g[@class='map-replay-only']/circle[@class='map-dot']")
        self.assertEqual((placed.get("cx"), placed.get("cy")), ("169.00", "164.00"))
        evidence = only(marker, "g[@class='map-log-only']")
        self.assertEqual(only(evidence, "rect").get("data-basis"), "held")
        self.assertIsNotNone(evidence.find("g[@class='map-clearance-point']/circle[@class='map-dot']"))
        roster_label, = (b["aria-label"] for b in Elements(html).buttons if b.get("aria-controls") == marker.get("id"))
        self.assertIn("possible dodge in Show log positions", roster_label)
        self.assertEqual(only(evidence, "circle[@class='map-replay-centre']").get("cx"), "169.00")
        self.assertEqual([p.get("data-event") for p in evidence.findall("circle[@class='map-sample-point']")], ["5", "15"])
        # A carried position has only one logged endpoint. Its unique dodge
        # stays in the same place when the checkbox reveals that endpoint.
        del frame["next_positions"]
        html = mechanic_diagram(self.finding, self.result, 0)
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[0])
        marker = only(plot, "g[@data-player='1']")
        self.assertEqual([child.tag for child in marker], ["title", "g", "g"])
        evidence = only(marker, "g[@class='map-log-only']")
        self.assertEqual(only(evidence, "circle[@class='map-sample-point']").get("data-side"), "before")
        self.assertIsNone(evidence.find("line[@class='map-sample-chord']"))
        example = only(marker, "g[@class='map-clearance-point']/circle[@class='map-dot']")
        link = only(evidence, "line[@class='map-clearance-line']")
        self.assertEqual((example.get("cx"), example.get("cy")), (link.get("x2"), link.get("y2")))
        frame["players"][0]["time_ms"] = 4000
        html = mechanic_diagram(self.finding, self.result, 0)
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[0])
        self.assertIsNone(plot.find(".//g[@class='map-clearance-point']"))
        self.assertIsNotNone(plot.find(".//rect[@data-kind='observed']"))

    def test_damage_target_marker_follows_packet_time_and_exposes_a_conflicting_receipt(self):
        frame = self.frames[0]
        cast, = frame["casts"]
        calculated = {"time_ms": 4000, "event": 11, "position": [98, 200]}
        hit = {"player": 1, "time_ms": 4300, "event": 12, "position": [125, 200], "amount": 43,
               "calculated": calculated, "conflicting_position_events": [12, 14]}
        cast.update(hit_players=1, hits=[hit])
        receipt = {**hit, "name": cast["name"], "cast_time_ms": 4000, "cast_event": cast["event"]}
        self.frames.insert(2, {"time_ms": 4300, "casts": [], "removals": [], "players": [],
                               "radius": None, "damage_receipts": [receipt]})
        frame["players"] = [{"player": 1, **calculated}]
        self.frames[-2]["radius"] = 134
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertNotIn('data-time-ms="4300"', html)
        self.assertNotIn("map-packet-jump", html)
        self.assertIn("Damage +0.300 s", html)
        self.assertNotIn("simultaneous coordinates disagree", html)

        # If the receipt shares a genuine milestone, the crosshair belongs to that exact time.
        self.finding["onset_ms"] = 4300
        html = mechanic_diagram(self.finding, self.result, 0)
        plots = [ElementTree.fromstring(svg) for svg in re.findall(r"<svg .*?</svg>", html)]
        for index, event, x in [(0, "11", "158.00"), (1, "12", "185.00")]:
            mark = only(plots[index], "g[@class='map-hit-evidence map-log-only']/g/path[@class='map-packet-position']")
            self.assertEqual((mark.get("data-events"), mark.get("transform")), (event, f"translate({x} 160.00)"))
        captions = [ElementTree.fromstring(s) for s in re.findall(r"<figcaption>.*?</figcaption>", html)]
        self.assertEqual(captions[1].findtext("div/span[@class='map-packet-key map-log-only']"), "Hit sample")
        self.assertTrue(all("position samples disagree" not in "".join(c.itertext()).lower() for c in captions))
        details = [ElementTree.fromstring(s) for s in re.findall(
            r'<div class="map-diagnostics map-log-only">.*?</div>', html)]
        receipt = "".join(details[1].itertext())
        self.assertIn("Damage landed 0.300 s after cast at 0:04.000.", receipt)
        self.assertIn("Position samples at 0:04.300 · events 12, 14.", receipt)
        self.assertIsNone(plots[1].find(".//circle[@class='map-dot']"))
        self.assertIsNone(plots[1].find(".//circle[@class='map-aoe']"))
        self.assertNotIn("map-packet-jump", html)

    def test_peer_disagreement_is_visible_even_without_a_dot_in_the_subject_frame(self):
        cast = self.frames[0]["casts"][0]
        cast.update(hit_players=0, hits=[], footprint={
            "observed_reach": 30, "hit_count": 4, "pull_count": 2, "evidence": [],
            "nearest_miss": 12, "conflict_count": 2, "status": "contradicted"})
        self.assertEqual(disputed_cast_events(self.finding), {10})
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertNotIn('<aside class="map-warning"', html)
        warning = ElementTree.fromstring(re.findall(r'<aside class="map-comparison".*?</aside>', html)[0])
        self.assertEqual(warning.findtext("ul/li"),
                         "Beacon cast-time samples disagree · no recorded hit at 12.0 log units, hit at 30.0.")

    def test_boundary_comparison_uses_the_rendered_hundredths_exactly(self):
        circle = Circle(160.1, 200.2, 5)
        self.assertTrue(circle.contains((163.1, 204.2)))
        self.assertFalse(circle.contains((163.1, 204.21)))

    def test_locator_shades_combined_hit_and_miss_constraints_for_each_living_player(self):
        frame = self.frames[-1]
        base = frame["casts"][0]
        stationary = {"lower": 20, "upper": 30, "status": "supported", "hit_pulls": 3, "miss_pulls": 4,
                      "holdout_tests": 12, "holdout_errors": 0, "holdout_ambiguous": 2, "evidence": []}
        bounded = {"observed_reach": None, "evidence": [], "display_basis": "stationary", "stationary": stationary}
        provisional = {**bounded, "display_basis": "stationary_candidate", "stationary": {**stationary, "status": "limited"}}
        frame["casts"] = [
            {**base, "event": 80, "position": [100, 200], "footprint": bounded,
             "hit_players": 1, "hits": [{"player": 1, "event": 90, "amount": 30}]},
            {**base, "event": 81, "position": [100, 304], "footprint": provisional, "hit_players": 0, "hits": []},
            {**base, "event": 82, "position": [125, 200], "footprint": bounded,
             "hit_players": None, "hits": [{"player": 1, "event": 92, "amount": 25},
                                            {"player": 4, "event": 93, "amount": 10},
                                            {"player": 2, "event": 94, "amount": 0}, {"player": 5, "event": 95}]},
            {**base, "event": 83, "footprint": {"observed_reach": 10, "evidence": [], "hit_count": 1, "pull_count": 1},
             "hit_players": 0, "hits": []}]
        frame["players"] = [{"time_ms": 6000, "event": 70+p, "player": p, "position": [100, 205]} for p in (1, 2)]
        frame["zero_hp"] = [{"player": 3, "time_ms": 5980, "event": 67}]
        self.result["map_deaths"] = [{"player": 4, "time_ms": 5800, "event": 63, "end_ms": None}]
        self.result["player_jobs"][5] = "Monk"
        frame["health"] = [{"player": 5, "hp": 850, "max_hp": 1000, "time_ms": 5900, "event": 65,
                            "resource_side": "target", "event_type": "heal"}]
        html = mechanic_diagram(self.finding, self.result, 0)
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[-1])
        overlay = only(plot, "g[@class='map-outcome-regions']")
        self.assertLess(list(plot).index(overlay), list(plot).index(plot.findall("circle[@class='map-aoe']")[0]))
        # The furthest edge lies 134 units south, giving exactly one SVG unit per log unit.
        cores = [(s.get("data-event"), s.get("data-players"), s.get("cx"), s.get("cy"), s.get("r"))
                 for s in overlay.findall("circle")]
        self.assertEqual(cores, [("80", "2 5", "160.00", "160.00", "20.00"),
                                 ("81", "1 2 5", "160.00", "264.00", "20.00")])
        exteriors = [(s.get("data-event"), s.get("data-players"), s.get("fill-rule"), s.attrib["d"].split("Z ", 1)[1])
                     for s in overlay.findall("path")]
        self.assertEqual(exteriors, [
            ("80", "1", "evenodd", "M130.00 160.00 A30.00 30.00 0 1 0 190.00 160.00 "
             "A30.00 30.00 0 1 0 130.00 160.00Z"),
            ("82", "1", "evenodd", "M155.00 160.00 A30.00 30.00 0 1 0 215.00 160.00 "
             "A30.00 30.00 0 1 0 155.00 160.00Z")])
        x, y, w, h = map(float, plot.attrib["viewBox"].split())
        for path in overlay.findall("path"):
            rect = path.attrib["d"].split("Z", 1)[0]
            edges = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", rect)]
            for value, expected in zip(edges, [x, y, x + w, y + h, x], strict=True):
                self.assertAlmostEqual(value, expected, delta=.01)
        buttons = Elements(html).buttons
        self.assertTrue(any("at or beyond the outer edge of casts 80, 82" in b["aria-label"] for b in buttons))
        unknown, = (b for b in buttons if b["aria-controls"] == "map-7-0-frame-4-outcomes")
        self.assertIn("position unknown", unknown["aria-label"])
        self.assertIn("inside the core of casts 80, 81", unknown["aria-label"])
        styles = diagram_styles([{**self.result, "radial_findings": [self.finding]}])
        for action in (":hover", ":focus"):
            self.assertIn(f'.map-member[data-player="5"] button{action}) .map-ruled-out[data-players~="5"]', styles)

    def test_stationary_band_draws_repeated_limits_and_distinguishes_uncertain_membership(self):
        frame = self.frames[0]
        cast, = frame["casts"]
        stationary = {"lower": 10, "upper": 20, "status": "limited", "hit_pulls": 2, "miss_pulls": 4,
                      "surrounding_hits": False, "surrounding_misses": True, "holdout_tests": 11,
                      "holdout_errors": 0, "holdout_ambiguous": 4, "evidence": ["Trial/fight 4/event 31"]}
        cast.update(hit_players=1, hits=[{"player": 1, "event": 77}], footprint={
            "observed_reach": 95, "hit_count": 8, "pull_count": 5, "evidence": [],
            "display_radius": 15, "display_basis": "stationary_candidate", "stationary": stationary})
        frame["players"] = [{"time_ms": 4000, "event": 30+p, "player": p, "position": [100, 200+d]}
                            for p, d in ((1, 10), (2, 15), (3, 20))]
        self.assertEqual(disputed_cast_events(self.finding), set())
        html = mechanic_diagram(self.finding, self.result, 0)
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[0])
        inner = only(plot, "circle[@class='map-aoe anchor-aoe']")
        band = only(plot, "circle[@class='map-aoe-band anchor-aoe']")
        # 40 log units map to 134 SVG units through the common scale across all frames.
        self.assertEqual((inner.get("r"), band.get("r"), band.get("stroke-width"), band.get("data-outer-r")),
                         ("33.50", "50.250", "33.50", "67.00"))
        self.assertIn("Provisional AoE edge 10.0–20.0 log units", html)
        self.assertIn("in the uncertain edge band · Ash &lt;Test&gt;", html)
        self.assertNotIn("map-warning-summary", html)

        cast["footprint"].update(observed_reach=None, hit_count=0, pull_count=0)
        wave = map_frames(mechanic_diagram(self.finding, self.result, 0))[0]
        self.assertEqual(only(wave, ".//circle[@class='map-aoe-band anchor-aoe']").get("data-outer-r"), "67.00")

        # The farthest hit is inside. The nearest non-recipient is outside. A
        # reversed packet fails on both bounds; the mid-band player stays undecided.
        cast["hits"] = [{"player": 3, "event": 78}]
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertEqual(disputed_cast_events(self.finding), {10})
        warning = ElementTree.fromstring(re.findall(r'<aside class="map-warning".*?</aside>', html)[0])
        self.assertEqual(warning.findtext("ul/li"),
                         "Beacon · No hit · cast-time sample inside · River. Hit · cast-time sample outside · Cloud.")

    def test_interpolates_a_moving_player_at_a_wave_and_keeps_the_timed_sources(self):
        frame = self.frames[-1]
        frame["players"] = [{"player": 1, "time_ms": 5900, "event": 101, "position": [105, 194],
                             "event_type": "heal", "resource_side": "target", "tick": True},
                            {"player": 2, "time_ms": 6000, "event": 102, "position": [120, 196]}]
        frame["next_positions"] = [{"player": 1, "time_ms": 6300, "event": 103, "position": [165, 202],
                                    "event_type": "calculateddamage", "resource_side": "source"}]
        for cast in frame["casts"]:
            cast.update(hit_players=1, hits=[{"player": 2, "event": 104, "time_ms": 6487}])
        html = mechanic_diagram(self.finding, self.result, 0)
        plot = ElementTree.fromstring(re.findall(r"<svg .*?</svg>", html)[-1])
        # 100 of 400 ms elapsed. The moving player should be at (120,196),
        # which is independently observed for player 2 in the same frame.
        estimated = only(plot, "g[@data-player='1']/g[@data-position='interpolated']/circle[@class='map-dot']")
        observed = only(plot, "g[@data-player='2']/circle[@class='map-dot']")
        self.assertEqual(estimated.attrib, observed.attrib)
        original = only(plot, "g[@data-player='1']/g[@class='map-log-only']/circle[@class='map-dot']")
        self.assertNotEqual(original.get("cx"), estimated.get("cx"))
        self.assertIn("1 at frame time, 1 interpolated", html)
        marker = only(plot, "g[@data-player='1']")
        self.assertEqual((marker.get("data-event"), marker.get("data-time-ms")), ("101", "5900"))
        self.assertIn("next sample at 0:06.300", html)
        self.assertIn("Spark · Pulse ×2 resolved · 1 hit on Ash &lt;Test&gt;.", html)

    def test_no_following_coordinate_or_confirmed_damage_leaves_last_sample_and_hit_uncertainty(self):
        frame = self.frames[-1]
        frame["players"] = [{"player": 2, "time_ms": 5600, "event": 40, "position": [120, 196]}]
        frame["casts"][0].update(hit_players=0, hits=[])
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertIn("Spark · Pulse ×2 resolved · Hit count unknown.", html)
        self.assertIn("Player positions · 1 last known.", html)
        self.assertIn("Logged positions · 1 from 0.400 s earlier.", html)
        frame["casts"][1].update(hit_players=0, hits=[])
        self.assertIn("Spark · Pulse ×2 resolved · 0 player hits.", mechanic_diagram(self.finding, self.result, 0))

    def test_partial_wave_names_confirmed_recipients_before_coincident_status_events(self):
        wave = self.frames[-1]
        wave["removals"] = [38]
        wave["casts"][0].update(hit_players=2, hits=[{"player": 1, "event": 60}, {"player": 2, "event": 61}])
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertIn("Spark · Pulse ×2 resolved · At least 2 hits on River, Ash &lt;Test&gt;. "
                      "Mark ended on Cloud Fen.", html)

    def test_wave_counts_delayed_packets_and_prioritises_lethal_over_survived_avoidable_hits(self):
        wave = self.frames[-1]
        first, second = wave["casts"]
        first.update(hit_players=1, hits=[{"player": 1, "event": 60, "time_ms": 6400}])
        second.update(hit_players=2, hits=[{"player": 1, "event": 61, "time_ms": 6450},
                                           {"player": 2, "event": 62, "time_ms": 6500}])
        wave["health_outcomes"] = [
            {"cast_event": c["event"], "hit_event": h["event"], "hit_ms": h["time_ms"], "player": h["player"],
             "name": c["name"], "pre_hit": None, "after": None}
            for c in wave["casts"] for h in c["hits"]]

        def caption_and_alert():
            html = mechanic_diagram(self.finding, self.result, 0)
            label, = (label for label in re.findall(r'<label title="[^"]*"><input type="radio".*?</label>', html)
                      if 'id="map-7-0-time-4"' in label)
            return Elements(label).controls[0]["aria-label"], re.findall(r'<b class="([^"]+)" aria-hidden="true">!</b>', label)

        text = "0:06.000 · Spark · Pulse ×2 resolved · 3 hits on River ×2, Ash <Test>"
        self.assertEqual(caption_and_alert(), (text + ".", []))
        evidence = ["Report/fight 7/event 60", "Report/fight 3/event 90", "Report/fight 3/event 85"]
        first["hits"][0]["avoidable_evidence"] = evidence
        text = text.replace("River ×2", "River ×2 (1 avoidable hit survived)")
        self.assertEqual(caption_and_alert(), (text + ".", ["map-avoidable-mark"]))
        second["hits"][1]["avoidable_evidence"] = ["Report/fight 7/event 62", "Report/fight 3/event 90"]
        self.assertEqual(caption_and_alert(), (text + " (avoidable, survived).", ["map-avoidable-mark"]))
        second["hits"][1]["death_event"] = 70
        wave["health_outcomes"][2].update(death_event=70, death_ms=6800)
        self.assertEqual(caption_and_alert(), (text + " (lethal).", ["map-warning-mark"]))

    def test_log_overlay_keeps_cast_markers_without_an_event_list(self):
        first, second = self.frames[-1]["casts"]
        first["roster_evidence"], second["roster_evidence"] = [8, 3, 8], [3, 8]
        html = mechanic_diagram(self.finding, self.result, 0)
        self.assertNotIn("Position samples and events", html)
        self.assertNotIn("map-sources", html)
        self.assertIn("Show log positions", html)
        wave = map_frames(html)[-1]
        casts = wave.findall(".//g[@class='map-cast']")
        self.assertEqual([cast.get("data-event") for cast in casts], ["46", "47"])
