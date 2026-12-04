import base64
import hashlib
import io
import os
import re
import time
import unittest
from contextlib import redirect_stdout
from html import unescape
from html.parser import HTMLParser
from unittest.mock import patch

from raid_analysis.cli import _details
from raid_analysis.reporting.brief import BriefEvent
from raid_analysis.reporting.html_report import _brief_row, _pull_diagrams, render_report
from raid_analysis.service import ReportReview


class ReportElements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pulls = {}
        self.images = []
        self.tags = set()
        self.disclosures = []
        self.detail_path = []
        self.in_summary = False
        self.text_nodes = []
        self.badges = {}
        self.active_badge = None
        self.badge_depth = 0
        self.grid_headers = []
        self.grid_rows = {}
        self.grid = None
        self.cell_depth = 0

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        attributes = {name: value or "" for name, value in attrs}
        fragment = attributes.get("id", "")
        if fragment.startswith("pull-") and attributes.get("class") == "pull":
            self.pulls[fragment] = tag, "open" in attributes
        if tag == "details":
            self.disclosures.append((attributes.get("class"), "open" in attributes))
        if tag in {"details", "article"}:
            self.detail_path.append(fragment or attributes["class"])
        if tag == "summary":
            self.in_summary = True
        if tag == "img":
            self.images.append(attributes.get("src", ""))
        if "pull-grid" in attributes.get("class", "").split():
            self.grid = []
            if "columns" not in attributes["class"].split():
                self.grid_rows[self.detail_path[-1]] = self.grid
            else:
                self.grid_headers.append(self.grid)
        if tag == "span":
            if self.grid is not None:
                if self.cell_depth == 0:
                    self.grid.append("")
                self.cell_depth += 1
            if self.active_badge is not None:
                self.badge_depth += 1
            elif "badge" in attributes.get("class", "").split():
                self.active_badge = attributes["class"]
                self.badges[self.active_badge] = ""
                self.badge_depth = 1

    def handle_endtag(self, tag):
        if tag in ("div", "summary"):
            self.grid = None
        if tag == "span" and self.grid is not None:
            self.cell_depth -= 1
        if tag in {"details", "article"}:
            self.detail_path.pop()
        if tag == "summary":
            self.in_summary = False
        if tag == "span" and self.active_badge is not None:
            self.badge_depth -= 1
            if self.badge_depth == 0:
                self.active_badge = None

    def handle_data(self, data):
        if self.grid is not None and self.cell_depth > 0:
            self.grid[-1] += data
        if self.detail_path and data.strip():
            self.text_nodes.append((tuple(self.detail_path), self.in_summary, data.strip()))
        if self.active_badge is not None:
            self.badges[self.active_badge] += data


class HtmlReportTests(unittest.TestCase):
    def test_past_circle_matches_remain_collapsed_with_fitted_ranges_and_alternatives(self):
        pull = {"pull": 1, "summary": "Clear.", "outcome": "clear", "encounter": "Arena", "deaths": 0,
                "engine_version": "1", "knowledge_revision": "a"}
        self.assertNotIn("<summary>Encounter knowledge</summary>", render_report("Sample", ReportReview([pull], [], 1)))
        history = {"abilities": [], "applied_statuses": [], "expanding_circles": [{
            "status_name": "Countdown", "anchor_name": "Pulse <cast>", "anchor_event": 12,
            "speed_range_per_second": [20, 25], "onset_offset_range_ms": [-150, 300],
            "alternative_anchors": [{"name": "Flare"}], "player_timer_competitive": True,
            "followup_effects": [{"attack_name": "Wave", "effect_name": "Exposure", "duration_range_ms": [800, 800]}],
        }]}
        document = render_report("Sample", ReportReview([{**pull, "encounter_history": history}], [], 1))
        elements = ReportElements()
        elements.feed(document)
        self.assertIn(("encounter-history", False), elements.disclosures)
        self.assertNotIn("cast", elements.tags)
        notes = " ".join(text for path, summary, text in elements.text_nodes
                         if path == ("pull-1", "encounter-history") and not summary)
        for expected in ("Pulse <cast>", "cast event 12", "20–25 FF Logs coordinate units/s",
                         "-0.150 to +0.300 s", "possible origins included Flare", "Player-specific timing also fit",
                         "Wave damaged the carrier", "Exposure (logged duration 0.800 s)"):
            self.assertIn(expected, notes)

    def test_offline_report_permits_only_the_packaged_script(self):
        review = ReportReview([], [], 0)
        document = render_report("</script><script>console.log(1)</script>", review)
        script, = re.findall(r"<script>(.*?)</script>", document, re.DOTALL)
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn(f"default-src 'none'; script-src 'sha256-{digest}';", document)

    def test_featured_diagram_follows_the_callout_removal_event(self):
        # Separate applications can end in the same log frame. Time alone cannot select the map.
        findings = [{"anchor": {"event": event, "time_ms": 4000},
                     "map_frames": [{"removals": [event], "time_ms": 9000}],
                     "carriers": [{"removal_event": 30}, {"removal_event": event}]} for event in (10, 20, 30)]
        result = {"radial_findings": findings}
        brief = [BriefEvent(9000, "First callout.", 30), BriefEvent(9000, "Next callout.", 20),
                 BriefEvent(9000, "Missing source."), BriefEvent(9001, "Mismatched timestamp.", 30)]
        with patch("raid_analysis.reporting.html_report.mechanic_diagram", side_effect=["earlier", "other", "closing"]) as draw:
            diagrams, targets = _pull_diagrams(result, brief)
        self.assertEqual(diagrams, "earlierotherclosing")
        self.assertEqual(targets, {brief[0]: (2, 0), brief[1]: (1, 0)})
        self.assertEqual([call.kwargs["focus_event"] for call in draw.call_args_list], [None, 20, 30])
        self.assertEqual([call.kwargs["initially_open"] for call in draw.call_args_list], [False, False, True])
        findings[0]["map_frames"] = []
        with patch("raid_analysis.reporting.html_report.mechanic_diagram", side_effect=["first available", "later"]) as draw:
            self.assertEqual(_pull_diagrams(result, []), ("first availablelater", {}))
        self.assertEqual([call.kwargs["initially_open"] for call in draw.call_args_list], [True, False])

    def test_unmapped_wipe_event_leaves_other_named_maps_collapsed(self):
        anchor = {"event": 10, "ability": 18, "name": "Beacon", "time_ms": 4000,
                  "source": 4, "instance": 1, "position": [100, 200]}
        frame = {"time_ms": 4000, "radius": None, "casts": [anchor], "players": [], "removals": []}
        finding = {"anchor": anchor, "onset_ms": 4250, "map_frames": [frame], "carriers": [],
                   "status_name": "Mark", "validation": {"player_timer_competitive": False}}
        result = {"pull": 2, "outcome": "wipe", "encounter": "Arena", "summary": "Wipe.", "deaths": 0,
                  "wipe_sequence": {"kind": "wipe_call"}, "radial_findings": [finding],
                  "timeline": [{"kind": "wipe_call", "time_ms": 9500}]}
        doc = render_report("Sample", ReportReview([result], [], 1))
        elements = ReportElements()
        elements.feed(doc)
        self.assertIn(("mechanic-diagram", False), elements.disclosures)
        self.assertNotIn(("mechanic-diagram", True), elements.disclosures)
        self.assertEqual(elements.pulls, {"pull-2": ("details", False)})
        self.assertLess(doc.index('<span class="clock">0:09.500</span>'), doc.index("<h3>Other mapped mechanics</h3>"))
        self.assertIn('<summary>Beacon <span class="clock">', doc)
        self.assertNotIn('class="brief-map-jump"', doc)

        # A cast at the same time as a closing event only matches its own source number.
        result["wipe_sequence"] = {"kind": "linked_losses"}
        event = BriefEvent(4000, "Burst hit the party.", cast_event=15)
        diagrams, targets = _pull_diagrams(result, [event])
        self.assertEqual(targets, {})
        self.assertIn('id="map-2-0" class="mechanic-diagram"', diagrams)
        self.assertNotIn('class="mechanic-diagram" open', diagrams)

    def test_map_headings_use_descending_anchor_times_across_mechanic_types(self):
        def radial(event, at):
            anchor = {"event": event, "ability": 18, "name": "Beacon", "time_ms": at,
                      "source": 4, "instance": 1, "position": [100, 200]}
            frame = {"time_ms": at, "radius": None, "casts": [anchor], "players": [], "removals": []}
            return {"anchor": anchor, "onset_ms": at, "map_frames": [frame], "carriers": [],
                    "status_name": "Mark", "validation": {"player_timer_competitive": False}}

        early = {"event": 15, "time_ms": 2000, "name": "Pulse", "position": [0, 0],
                 "target_kind": "no_player", "target": -1, "hit_players": 0, "hits": []}
        late = {**early, "event": 20, "time_ms": 600001}
        tower = {"name": "Pulse", "anchor": late, "map_frames": [
            {"kind": "towers", "time_ms": c["time_ms"], "towers": [c], "casts": [c]} for c in (early, late)]}
        callout = BriefEvent(30001, "First issue.", cast_event=10)
        result = {"pull": 7, "outcome": "wipe", "radial_findings": [radial(10, 30001), radial(30, 180000)],
                  "tower_maps": [tower]}
        diagrams, targets = _pull_diagrams(result, [callout])
        elements = ReportElements()
        elements.feed(diagrams)
        headings = [(path[0], text) for path, summary, text in elements.text_nodes
                    if summary and len(path) == 1 and text[0].isdigit()]
        self.assertEqual(headings, [("map-7-2", "10:00.001"), ("map-7-1", "3:00.000"), ("map-7-0", "0:30.001")])
        self.assertEqual([opened for kind, opened in elements.disclosures if kind == "mechanic-diagram"],
                         [False, False, True])
        self.assertEqual(targets[callout], (0, 0))

        clear = {**result, "outcome": "clear", "encounter": "Arena", "summary": "Clear.", "deaths": 1}
        document = render_report("Sample", ReportReview([clear], [], 1), selected_pull=7)
        elements = ReportElements()
        elements.feed(document)
        self.assertEqual([opened for kind, opened in elements.disclosures if kind == "mechanic-diagram"],
                         [False, False, False])
        self.assertNotIn('class="pull-brief"', document)
        self.assertNotIn("<h3>Other mapped mechanics</h3>", document)

    def test_tower_callouts_open_the_correct_wave_without_a_peer_comparison(self):
        first = {"time_ms": 2000, "casts": [{"event": 6}, {"event": 7}]}
        second = {"time_ms": 6000, "casts": [{"event": 22}, {"event": 23}]}
        hit = {"time_ms": 6420, "casts": [{"event": 27}], "towers": second["casts"]}
        brief = [BriefEvent(6000, "Southern cast hit nobody.", cast_event=23, note="Evidence <pair>"),
                 BriefEvent(6420, "A later hit.", cast_event=27)]
        result = {"pull": 2, "outcome": "wipe",
                  "radial_findings": [{"anchor": {"event": 10, "time_ms": 6000}, "map_frames": [second, hit]}],
                  "tower_maps": [{"anchor": {"event": 6, "time_ms": 2000}, "map_frames": [first, second, hit]}]}
        old_tower_at_impact = BriefEvent(6420, "Earlier tower.", cast_event=23)
        with patch("raid_analysis.reporting.html_report.mechanic_diagram", return_value="earlier") as radial, \
                patch("raid_analysis.reporting.html_report.tower_diagram", return_value="towers") as tower:
            diagrams, targets = _pull_diagrams(result, [*brief, old_tower_at_impact])
        self.assertEqual(diagrams, "earliertowers")
        self.assertEqual(targets, {brief[0]: (1, 1), brief[1]: (1, 2)})
        self.assertTrue(tower.call_args.kwargs["initially_open"])
        self.assertEqual(tower.call_args.kwargs["focus_event"], 23)
        self.assertFalse(radial.call_args.kwargs["initially_open"])
        line = _brief_row(result, brief[0], targets[brief[0]])
        self.assertIn('data-time-control="map-2-1-time-1"', line)
        for row in (line, _brief_row(result, brief[0], None)):
            self.assertIn("Southern cast hit nobody.", row)
            self.assertNotIn("<details", row)
            self.assertNotIn("Evidence", row)

    def test_cast_callout_uses_its_own_occurrence_and_an_entire_timed_row_activates_its_frame(self):
        cast = {"event": 32, "time_ms": 4000, "name": "Pulse"}
        events = [BriefEvent(4000, "Possible expanding circle.", cast_event=32),
                  BriefEvent(4500, "River’s removal.", 44), BriefEvent(4000, "No recorded map event.")]
        earlier = {"anchor": {"event": 10, "time_ms": 2000},
                   "map_frames": [{"time_ms": 4000, "removals": [], "casts": [cast]}]}
        current = {"anchor": cast, "carriers": [{"player": 5, "removal_event": 44}],
                   "map_frames": [{"time_ms": 4000, "removals": [], "casts": [cast]},
                                                   {"time_ms": 4500, "removals": [44], "casts": []}]}
        result = {"pull": 3, "radial_findings": [earlier, current]}
        with patch("raid_analysis.reporting.html_report.mechanic_diagram", side_effect=["current", "earlier"]) as draw:
            diagrams, targets = _pull_diagrams(result, events)
        self.assertEqual(diagrams, "currentearlier")
        self.assertEqual([call.kwargs["initially_open"] for call in draw.call_args_list], [True, False])
        self.assertEqual(targets, {events[0]: (1, 0), events[1]: (1, 1)})
        row = _brief_row(result, events[1], targets[events[1]])
        self.assertEqual(row, '<li><button type="button" class="brief-map-jump" data-time-control="map-3-1-time-1" '
                         'aria-controls="map-3-1-frame-1"><span class="clock">0:04.500</span> '
                         '<span>River’s removal.</span></button></li>')
        self.assertNotIn("<button", _brief_row(result, events[2], targets.get(events[2])))
        frame = current["map_frames"][1]
        frame["health_outcomes"] = [
            {"removal_event": 44, "player": 7, "hit_ms": 4580, "death_event": 80},
            {"removal_event": 45, "player": 5, "hit_ms": 4610, "death_event": 81},
            {"removal_event": 44, "player": 5, "hit_ms": 4680}]
        self.assertNotIn("Lethal hit", _brief_row(result, events[1], targets[events[1]]))
        frame["health_outcomes"][-1]["death_event"] = 82
        self.assertEqual(_brief_row(result, events[1], targets[events[1]]), row)

    def test_offline_pull_keeps_its_brief_and_the_terminal_retains_detailed_evidence(self):
        revision = "1234567890abcdef"
        source = "Sample/fight 2/event 17"
        wipe = {
            "pull": 2, "encounter": "The <arena-name> & Vault", "outcome": "wipe",
            "duration_ms": 9800, "summary": "Wipe. Several deaths followed <ability-name>.",
            "deaths": 4, "root_cause": None, "responsibility": None, "wipe_called": False,
            "terminal_event": None, "terminal_evidence": [],
            "wipe_sequence": {"kind": "linked_losses", "text": "Four deaths followed <ability-name>.",
                              "evidence": ["Sample/fight 2/event 16"]},
            "player_names": {1: "River Vale", 2: "Ash <Example>"},
            "enemy_names": {7: "Husk <summon>"},
            "nearby_statuses": [{"time_ms": 5500, "name": "Countdown", "players": [1, 2],
                                 "evidence": ["Sample/fight 2/event 6"]}],
            "nearby_casts": [{"time_ms": 6200, "source": 7, "ability": 22, "name": "Pulse", "count": 2,
                              "hit_players": 0, "distance_range": [30, 40], "evidence": ["Sample/fight 2/event 13"],
                              "origin_evidence": ["Sample/fight 2/event 10"]}],
            "overlaps": [{"name": "Pulse", "players": [1, 2], "status": "Exposure",
                          "first_ms": 6100, "second_ms": 6500, "duration_ms": 1500, "closing": True,
                          "carrier_status": "Countdown", "first_carrier": 2, "second_carrier": 1,
                          "carrier_removals": [
                              {"player": 2, "name": "Countdown", "time_ms": 6000, "event": 8,
                               "active_effect": None, "dispel": {"source": 1, "name": "Recovery"},
                               "evidence": ["Sample/fight 2/event 8"]},
                              {"player": 1, "name": "Countdown", "time_ms": 6400, "event": 15,
                               "active_effect": {"name": "Exposure", "time_ms": 6100, "duration_ms": 1700}, "dispel": None,
                               "evidence": ["Sample/fight 2/event 15"]}],
                          "clears": [{"pull": 4, "gap_ms": 2800}], "evidence": [source]}],
            "timeline": [{"kind": "death", "player_id": n, "time_ms": 8400,
                          "text": "FF Logs identifies <ability-name> as the killing ability.",
                          "evidence": [f"Sample/fight 2/event {16 + n}"]}
                         for n in range(1, 5)],
            "comparisons": [{"text": "Damage also observed on a clear.", "evidence": [source]}],
            "limitations": ["Individual responsibility is unknown."],
            "engine_version": "1", "knowledge_revision": revision, "player_jobs": {3: "DarkKnight"},
        }
        clear = {**wipe, "pull": 4, "outcome": "clear", "summary": "Clear.", "deaths": 1,
                 "encounter": "Another encounter",
                 "timeline": [{**wipe["timeline"][0], "evidence": ["Sample/fight 4/event 12"]}],
                 "comparisons": [], "limitations": [], "wipe_sequence": None, "overlaps": [],
                 "nearby_statuses": [], "nearby_casts": []}
        headline = "Two overlapping casts killed River Vale and Ash <Example>."
        lines = [BriefEvent(6400, "Ash <Example> lost Countdown during Exposure."),
                 BriefEvent(7450, "First hit."), BriefEvent(7450, "Second hit.")]
        with patch("raid_analysis.reporting.html_report.pull_brief", side_effect=[(headline, lines), ("", [])]):
            document = render_report("Sample", ReportReview([wipe, clear], [], 2), selected_pull=2,
                                     offline=True)
        elements = ReportElements()
        elements.feed(document)
        self.assertEqual(elements.pulls, {"pull-2": ("details", False), "pull-4": ("article", False)})
        self.assertEqual(elements.badges, {"badge wipe": "Wipe", "badge clear": "Clear"})
        self.assertIn(("pull-index", False), elements.disclosures)
        self.assertNotIn("Evidence and timeline", document)
        self.assertNotIn("Recorded player deaths", document)
        self.assertNotIn("Mechanic timeline", document)
        self.assertNotIn("Deaths per player", document)
        columns = ["Pull", "Encounter", "Outcome and findings", "Deaths", "Duration"]
        self.assertEqual(elements.grid_headers, [columns, columns])
        self.assertEqual(elements.grid_rows["pull-2"], [
            "Pull 2", f"Encounter {wipe['encounter']}", f"Wipe {headline}", "Deaths 4", "Duration 0:09",
        ])
        self.assertEqual([cell.strip() for cell in elements.grid_rows["pull-4"]],
                         ["Pull 4", "Encounter Another encounter", "Clear", "Deaths 1", "Duration 0:09"])
        self.assertEqual([t for path, summary, t in elements.text_nodes
                          if path == ("pull-2",) and not summary],
                         ["0:07.450", "First hit.", "0:07.450", "Second hit.", "0:06.400", lines[0].text])
        self.assertIn('<li><span class="clock">0:06.400</span> <span>Ash &lt;Example&gt; lost Countdown '
                      'during Exposure.</span></li>', document)
        timed = [
            ("0:05.500", "Countdown applied to 2 players."),
            ("0:06.000", "Recovery from River Vale dispelled Countdown on Ash <Example>."),
            ("0:06.200", "Husk <summon> · Pulse ×2 · No linked player hits · "
                         "Cast origin 30–40 log units from the overlap casts"),
            ("0:06.400", "Countdown ended on River Vale. FF Logs records no matching dispel. "
                         "Exposure had been active for 0.300 s, with 1.400 s left on its logged timer."),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            _details("Sample", wipe)
        text_rows = out.getvalue().splitlines()
        for time, detail in timed:
            self.assertTrue(any(row.lstrip().startswith(f"{time}  {detail}") for row in text_rows))
        for expected in (source, wipe["wipe_sequence"]["evidence"][0], wipe["timeline"][0]["text"],
                         wipe["comparisons"][0]["text"], wipe["limitations"][0], wipe["wipe_sequence"]["text"],
                         "River Vale and Ash <Example> died from the second Pulse.",
                         "Countdown ended on Ash <Example> just before the first cast and on River Vale",
                         "pull 4 (2.800 s)"):
            self.assertIn(expected, out.getvalue())
        for unsafe_tag in ("arena-name", "example", "ability-name", "summon"):
            self.assertNotIn(unsafe_tag, elements.tags)
        for expected in (wipe["encounter"], "Start time unavailable", "© SQUARE ENIX"):
            self.assertIn(expected, unescape(document))
        footer = document.split("<footer", 1)[1].split("</footer>")[0]
        self.assertIn(f"Engine 1 · Knowledge revision <code>{revision}</code>", footer)
        self.assertEqual(document.count(revision), 1)
        self.assertTrue(elements.images)
        self.assertTrue(all(image.startswith("data:image/") for image in elements.images))

        single = ReportElements()
        single.feed(render_report("Sample", ReportReview([clear], [], 1)))
        self.assertEqual(single.grid_headers, [columns])
        self.assertEqual(single.grid_rows["pull-4"][1], "Encounter Another encounter")

    def test_revision_footer_groups_actual_versions_and_keeps_copyright_visible(self):
        pull = {"pull": 1, "summary": "Clear.", "outcome": "clear", "encounter": "Arena", "deaths": 0,
                "engine_version": "1", "knowledge_revision": "<a>"}
        pulls = [pull, {**pull, "pull": 2, "engine_version": "2"}, {**pull, "pull": 3},
                 {**pull, "pull": 4, "knowledge_revision": "b"}]
        html = render_report("Sample", ReportReview(pulls, [], 4))
        body, footer = html.split("<footer", 1)
        self.assertNotIn("Knowledge revision", body)
        details, copyright = footer.split("</details>", 1)
        self.assertIn('<details class="revision-list"><summary>2 engine versions · 2 knowledge revisions</summary>', details)
        self.assertIn("Engine 1</div><ul><li>Pulls 1, 3 · <code>&lt;a&gt;</code></li>"
                      "<li>Pull 4 · <code>b</code></li></ul>", details)
        self.assertIn("Engine 2</div><ul><li>Pull 2 · <code>&lt;a&gt;</code></li></ul>", details)
        self.assertIn("© SQUARE ENIX", copyright)
        shared_revision = render_report("Sample", ReportReview(pulls[:2], [], 2))
        self.assertIn("<summary>2 engine versions · 1 knowledge revision</summary>", shared_revision)
        common_engine = render_report("Sample", ReportReview([pulls[0], pulls[2], pulls[3]], [], 3))
        footer = common_engine.split("<footer", 1)[1].split("</footer>")[0]
        self.assertEqual(footer.count("Engine 1"), 1)
        self.assertIn('<details class="revision-list"><summary>Engine 1 · 2 knowledge revisions</summary>', footer)
        self.assertIn("<li>Pulls 1, 3 · <code>&lt;a&gt;</code></li>", footer)
        empty = render_report("Sample", ReportReview([], [1], 1))
        self.assertNotIn("Knowledge revision", empty)
        self.assertIn("Evidence is unavailable for pulls 1.", empty)

    @unittest.skipUnless(hasattr(time, "tzset"), "requires control over the exporter timezone")
    def test_report_start_distinguishes_the_repeated_autumn_hour(self):
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, TZ="CET-1CEST,M3.5.0/2,M10.5.0/3"):
            time.tzset()
            for epoch, utc, offset in [(1729989000123, "00:30", "+02:00"),
                                       (1729992600123, "01:30", "+01:00")]:
                with self.subTest(offset=offset):
                    document = render_report("Sample", ReportReview([], [], 0, epoch))
                    self.assertIn(f'FF Logs report <code>Sample</code></span> <span>Started '
                                  f'<time datetime="2024-10-27T{utc}:00.123+00:00">'
                                  f'27 Oct 2024, 02:30 UTC{offset}</time>', document)
