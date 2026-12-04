import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from raid_analysis import cli, engine
from raid_analysis.cli import _details
from raid_analysis.reporting.html_report import render_report
from raid_analysis.reporting.map_geometry import MapGeometry
from raid_analysis.reporting.radial_report import contact_lines
from raid_analysis.service import ReportReview
from raid_analysis.storage import Store


def synthetic_pull(pull: int):
    """A translated origin and shuffled player distances, with a 100-unit/s front."""
    players = list(range(1, 9))
    directions = [(1, 0), (0, -1), (-1, 0), (0, 1), (0, -1), (-1, 0), (0, 1), (1, 0)]
    centre = {"x": -300 + 17 * pull, "y": 1100 - 31 * pull}
    start, launch = pull * 30_000, 3000
    names = {21: "Beacon", 25: "Mark", 44: "Burst", 56: "Exposure"}
    master = {"actors": [{"id": p, "subType": "Monk"} for p in players],
              "abilities": [{"gameID": k, "name": v} for k, v in names.items()]}
    fight = {"id": pull, "startTime": start, "endTime": start + 20_000, "kill": True,
             "inProgress": False, "hasEcho": False, "encounterID": 37, "difficulty": 8, "size": 8,
             "friendlyPlayers": players, "enemyNPCs": [{"id": 20}]}
    events = []

    def record(at, kind, source, ability, **data):
        events.append({"timestamp": start + at, "type": kind, "sourceID": source,
                       "abilityGameID": ability, **data})

    record(launch, "cast", 20, 21, sourceResources=centre, packetID=350)
    for i, player in enumerate(players):
        radius = 150 + 65 * ((i + pull) % len(players))
        dx, dy = directions[i]
        position = {"x": centre["x"] + dx * radius, "y": centre["y"] + dy * radius}
        removal = launch + radius * 10
        record(500, "applydebuff", -1, 25, targetID=player, duration=15_000)
        for at in range(500, removal + 801, 100):
            record(at, "cast", player, 70, sourceResources=position)
        record(removal, "removedebuff", -1, 25, targetID=player)
        packet = 900 + player
        record(removal + 50, "cast", 20, 44, targetID=player, packetID=packet)
        record(removal + 50, "applydebuff", 20, 56, targetID=player, packetID=packet,
               extraAbilityGameID=44, duration=1600)
        record(removal + 100, "damage", 20, 44, targetID=player, packetID=packet, amount=300)
        record(removal + 1650, "removedebuff", 20, 56, targetID=player)
    events.sort(key=lambda e: e["timestamp"])
    return engine.observe({"code": "Example", "startTime": 500_000, "masterData": master}, fight, events)


class RadialWorkflowTests(unittest.TestCase):
    def test_position_disagreement_is_shown_on_its_map_and_export_succeeds(self):
        examples = [synthetic_pull(p) for p in range(1, 9)]
        result = engine.analyse(examples[-1], engine.learn(examples[:-1]))
        result.update(pull=8, encounter="Synthetic encounter", duration_ms=20_000, engine_version="test",
                      player_jobs={}, player_names={}, knowledge_revision="test")
        finding, = result["radial_findings"]
        frame = next(f for f in finding["map_frames"] if f["time_ms"] == 3000)
        cast, = frame["casts"]
        self.assertEqual(cast["hit_players"], 0)
        # The synthetic party stands between 150 and 605 units away when the cast resolves.
        cast["footprint"] = {"observed_reach": 500, "status": "hits_only", "hit_count": 3,
                             "pull_count": 2, "evidence": []}
        review = ReportReview([result], [], 1)
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "raids.db"
            with Store(db):
                pass
            html = Path(directory) / "report.html"
            out, err = io.StringIO(), io.StringIO()
            with patch.object(cli.service, "results_for", return_value=review), redirect_stdout(out), redirect_stderr(err):
                status = cli.main(["--database", str(db), "analyse", "Example", "--offline", "--output", str(html)])
            self.assertEqual(status, 0)
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(out.getvalue().strip(), str(html))
            doc = html.read_text()
            self.assertNotIn("AoE sampling details", doc)
            self.assertIn('class="map-aoe', doc)
            self.assertIn('<p class="map-geometry-note">AoE estimate differs from a cast-time sample.', doc)
            self.assertIn("Show log positions", doc)

    def test_cast_checks_distinguish_disputed_radius_from_exact_held_and_interpolated_positions(self):
        footprint = {"status": "contradicted", "observed_reach": 5}
        cast = {"name": "Beacon", "ability": 21, "position": [0, 0], "event": 8, "hit_players": 0,
                "footprint": footprint}

        def occurrence(at, players, casts, following=()):
            frame = {"time_ms": at, "players": players, "next_positions": following, "radius": None,
                     "casts": casts, "removals": []}
            return {"map_frames": [frame], "carriers": [], "onset_ms": at, "anchor": cast}

        peer_only = occurrence(100, [], [cast])
        older = {"player": 1, "time_ms": 150, "position": [0, 0], "event": 9}
        newer = {"player": 1, "time_ms": 250, "position": [40, 0], "event": 18}
        held = occurrence(200, [older], [{**cast, "event": 14}], [newer])
        exact = occurrence(300, [{**newer, "time_ms": 300, "position": [2, 0]}],
                           [{**cast, "ability": 22, "event": 20}])
        comparison, = MapGeometry(peer_only).checks[100]
        self.assertTrue(comparison.comparison_disputed)
        self.assertFalse(comparison.position_sources)
        previous, = MapGeometry(held).checks[200]
        self.assertEqual(previous.position_sources, {"held"})
        self.assertTrue(previous.logged.disputed)
        self.assertFalse(previous.replay.disputed)
        measured, = MapGeometry(exact).checks[300]
        self.assertEqual(measured.position_sources, {"cast_time"})

        # Both endpoints lie outside the disk. Only the line between them crosses it.
        crossing = occurrence(200, [{**older, "position": [-40, 0]}], [cast], [newer])
        interpolated, = MapGeometry(crossing).checks[200]
        self.assertEqual(interpolated.position_sources, {"interpolated"})
        self.assertTrue(interpolated.replay.disputed)
        self.assertFalse(interpolated.logged.disputed)

    def test_held_out_clear_reports_the_crossing_and_the_recorded_consequence(self):
        subjects = [synthetic_pull(pull) for pull in range(1, 9)]
        obs = subjects[-1]
        self.assertEqual(engine.analyse(obs, engine.learn([obs]))["radial_findings"], [])
        result = engine.analyse(obs, engine.learn(subjects[:-1]))
        finding, = result["radial_findings"]
        self.assertEqual((finding["kind"], finding["status_name"], finding["anchor"]["name"]),
                         ("expanding_circle", "Mark", "Beacon"))
        self.assertAlmostEqual(finding["speed_per_second"], 100, delta=2)
        self.assertEqual(finding["validation"]["peer_pulls"], 7)
        first, = [c for c in finding["carriers"] if c["player"] == 1]
        self.assertEqual(first["contact_status"], "bracketed")
        self.assertLessEqual(first["crossing_ms"][0], 4500)
        self.assertGreaterEqual(first["crossing_ms"][1], 4500)
        self.assertEqual(first["followup"]["name"], "Burst")
        self.assertEqual(first["followup"]["effects"][0]["duration_ms"], 1600)
        chain, = finding["consequences"]
        self.assertEqual((chain["subject_matches"], chain["subject_removals"], chain["peer_matches"]), (8, 8, 56))

        result.update(pull=8, encounter="Test encounter", duration_ms=20_000, player_jobs={},
                      player_names={1: "Ash Vale"}, engine_version=engine.ENGINE_VERSION, knowledge_revision="test")
        html = render_report("Example", ReportReview([result], [], 1), selected_pull=8)
        review = ReportReview([{**result, "pull": 7, "radial_findings": []}, result], [], 2)
        overview = render_report("Example", review)
        selected = render_report("Example", review, selected_pull=8)
        for document in (overview, selected):
            self.assertIn('<article class="pull" id="pull-7">', document)
            self.assertIn('<details class="pull" id="pull-8">', document)
            self.assertIn('<details id="map-8-0" class="mechanic-diagram">', document)
            self.assertNotIn('class="pull-brief"', document)
        self.assertLess(overview.index('id="pull-7"'), overview.index('id="pull-8"'))
        self.assertLess(selected.index('id="pull-8"'), selected.index('id="pull-7"'))
        out = io.StringIO()
        with redirect_stdout(out):
            _details("Example", result)
        self.assertIn('<summary>Beacon <span class="clock">', html)
        self.assertIn("Inferred expanding circle · Beacon", out.getvalue())
        # The outside sample, removal, effect application and damage have distinct times.
        for when, text in [
            ("0:04.400", "Ash Vale · first crossing bracketed within the next 100 ms."),
            ("0:04.500", "Mark ended on Ash Vale."),
            ("0:04.550", "Exposure applied to Ash Vale (logged duration 1.6 s)."),
            ("0:04.600", "Burst hit Ash Vale."),
        ]:
            self.assertIn(f"  {when}  {text}  [Example/fight 8/event", out.getvalue())

    def test_packet_recipients_share_a_line_only_at_the_same_event_time(self):
        refs = [f"Example/fight 1/event {n}" for n in (1, 2, 3, 4, 5)]
        packet = {"event": 2, "ability": 9, "name": "Burst", "effects": [],
                  "hits": [{"time_ms": at, "event": n, "player": p}
                           for at, n, p in [(120, 3, 5), (125, 4, 7), (120, 5, 6)]]}
        carrier = {"player": 5, "removal_ms": 110, "contact_status": "insufficient_positions",
                   "followup": packet, "evidence": refs}
        rows = contact_lines({"status_name": "Mark", "carriers": [carrier]}, {5: "A", 6: "B", 7: "C"})
        self.assertEqual(rows, [
            (110, "Mark ended on A. First crossing unresolved.", refs),
            (120, "Burst hit A, B.", [refs[1], refs[2], refs[4]]),
            (125, "Burst hit C.", [refs[1], refs[3]]),
        ])
