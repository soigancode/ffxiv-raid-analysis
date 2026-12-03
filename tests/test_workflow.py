import io
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from raid_analysis import cli, engine, service
from raid_analysis.storage import StorageError, Store


class SampleAPI:
    def __init__(self):
        self.response_headers = {"cache-control": "private, no-cache"}
        self.request_started_at = time.time()
        self.page_cache_control = "private, no-cache"
        self.metadata_requests = 0
        self.requests = []
        self.fights = [
            {"id": i, "name": "Encounter", "encounterID": 41, "difficulty": 3,
             "startTime": i * 1000, "endTime": (i + 1) * 1000, "kill": i == 3,
             "inProgress": False, "hasEcho": False, "size": 2,
             "friendlyPlayers": [3, 4], "enemyNPCs": [{"id": 9}], "wipeCalledTime": None}
            for i in (1, 2, 3)
        ]

    def report(self, code: str) -> service.Record:
        self.metadata_requests += 1
        self.response_headers = {"cache-control": "private, no-cache"}
        return {"code": code, "visibility": "public", "startTime": 50_000,
                "endTime": 54_000, "revision": 1, "segments": 1,
                "masterData": {"abilities": [{"name": "Pulse", "gameID": 38}], "gameVersion": 1},
                "fights": self.fights}

    def event_page(self, code: str, fight_id: int, start: int | float,
                   end: int | float) -> tuple[list[service.Record], int | None]:
        self.requests.append((fight_id, start))
        self.response_headers = {"cache-control": self.page_cache_control}
        if start == fight_id * 1000:
            return [], fight_id * 1000 + 50
        return [{"type": "cast", "abilityGameID": 38, "sourceID": 9,
                 "timestamp": start + fight_id}], None


class ReportWorkflowTests(unittest.TestCase):
    def test_usage_lists_only_analyse_and_clear(self):
        self.assertIn("{analyse,clear}", cli.parser().format_usage())

    def test_offline_rejects_acquisition_options_before_opening_a_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raids.db"
            for options in (["--transient"], ["--encounter", "41"], ["--difficulty", "3"], ["--no-echo"], ["--echo"]):
                with self.subTest(options=options):
                    error = io.StringIO()
                    with self.assertRaises(SystemExit) as failure, redirect_stderr(error):
                        cli.main(["--database", str(path), "analyse", "Sample", "--offline", *options])
                    self.assertEqual(failure.exception.code, 2)
                    self.assertIn("--offline", error.getvalue())
            self.assertFalse(path.exists())

    def test_peer_roster_change_reprojects_retained_casts_without_refetching_events(self):
        api = SampleAPI()
        report = api.report("Sample")
        report["masterData"]["npcs"] = [{"id": 70, "name": "Wisp"}]
        events = [{"type": "cast", "timestamp": 1100, "sourceID": 70, "abilityGameID": 38,
                   "sourceInstance": 1, "sourceResources": {"x": 10, "y": 3}, "packetID": 51}]
        with Store(":memory:") as db, patch.object(api, "report", return_value=report), \
                patch.object(api, "event_page", return_value=(events, None)) as fetch:
            service.import_report(db, api, "Sample", fight_id=1)
            self.assertEqual(db.observation("Sample", 1)["resolved_casts"], [])
            # A fresh metadata query can add the faction fields to an older
            # snapshot. The subject's downloaded event pages remain reusable.
            report["fights"][0].update(friendlyNPCs=[], friendlyPets=[], enemyPets=[], enemyPlayers=[])
            report["fights"][0]["enemyNPCs"][0]["petOwner"] = None
            report["fights"][1]["enemyNPCs"].append({"id": 70})
            service.import_report(db, api, "Sample", fight_id=1)
            cast, = db.observation("Sample", 1)["resolved_casts"]
            self.assertEqual((cast["source"], cast["roster_evidence"]), (70, [2]))
            report["fights"][0]["friendlyNPCs"] = [{"id": 70}]
            service.import_report(db, api, "Sample", fight_id=1)
            self.assertEqual(db.observation("Sample", 1)["resolved_casts"], [])
            service.rebuild(db)
            self.assertEqual(db.observation("Sample", 1)["resolved_casts"], [])
            self.assertEqual(list(db.raw_events("Sample", 1)), events)
            fetch.assert_called_once()

    def test_wipe_sequence_keeps_timed_evidence_in_the_terminal_and_the_callout_in_html(self):
        api = SampleAPI()
        report = api.report("Sample")
        fight = report["fights"][0]
        fight.update(size=3, friendlyPlayers=[3, 4, 5])
        report["masterData"]["actors"] = [{"id": 3, "subType": "Sage"}, {"id": 4, "subType": "Monk"},
                                          {"id": 5, "subType": "Bard"}]
        rows = [{"type": "damage", "abilityGameID": 38, "sourceID": 9, "targetID": p,
                 "amount": 2000, "overkill": 40, "timestamp": 1300} for p in (3, 4)]
        rows.extend({"type": "death", "targetID": p, "timestamp": t}
                    for p, t in [(3, 1400), (4, 1420), (5, 1460)])
        with Store(":memory:") as db, patch.object(api, "report", return_value=report), \
             patch.object(api, "event_page", return_value=(rows, None)):
            service.import_report(db, api, "Sample", fight_id=1)
            review = service.results_for(db, "Sample")
            document = cli.render_report("Sample", review)
            output = io.StringIO()
            with redirect_stdout(output):
                cli._details("Sample", review.results[0])
        note = "The closing losses include 1 death with no recorded killing ability or linked lethal hit."
        self.assertNotIn('class="timeline"', document)
        headline = "Wipe trigger unknown · Pulse killed 2"
        self.assertIn(headline, document)
        self.assertIn(headline, output.getvalue())
        self.assertIn(f"Wipe sequence\n  0:00.400  Pulse killed 2. (20 ms span)\n  {note}\n", output.getvalue())
        self.assertIn("Sample/fight 1/event 5", output.getvalue())

    def test_enemy_labels_refresh_per_fight_without_refetching_or_reanalysing(self):
        api = SampleAPI()
        report = api.report("Sample")
        report["fights"][0]["enemyNPCs"] = [{"id": 9}, {"id": 10}, {"id": 11}]
        with Store(":memory:") as db, patch.object(api, "report", return_value=report):
            service.import_report(db, api, "Sample", fight_id=1)
            original = service.results_for(db, "Sample").results[0]
            self.assertEqual(original["enemy_names"], {})
            refreshed = [
                ([{"id": 9, "name": " Golem "}, {"id": 10, "name": " "}, {"id": 11, "name": None},
                  {"id": 17, "name": "Other encounter"}], {9: "Golem"}),
                ([{"id": 9, "name": "Sentinel"}, {"id": 10, "name": "Wisp"}], {9: "Sentinel", 10: "Wisp"}),
                (None, {}),
            ]
            with patch.object(api, "event_page") as pages, patch.object(engine, "analyse") as analyse:
                for actors, names in refreshed:
                    with self.subTest(names=names):
                        report["masterData"]["npcs"] = actors
                        service.import_report(db, api, "Sample", fight_id=1)
                        current = service.results_for(db, "Sample").results[0]
                        self.assertEqual(current, {**original, "enemy_names": names})
                pages.assert_not_called()
                analyse.assert_not_called()

    def test_actor_names_refresh_without_downloading_events_again(self):
        api = SampleAPI()
        report = api.report("Sample")
        actors = [{"id": 3, "subType": "Sage"}, {"id": 4, "subType": "Warrior"},
                  {"id": 8, "subType": "Bard"}]
        report["masterData"]["actors"] = actors
        rows = [{"type": "death", "targetID": player, "timestamp": 1900,
                 "killingAbilityGameID": 38} for player in (3, 4)]
        with Store(":memory:") as db, patch.object(api, "report", return_value=report), \
             patch.object(api, "event_page", return_value=(rows, None)) as pages:
            service.import_report(db, api, "Sample", fight_id=1)
            old = service.results_for(db, "Sample")
            original = io.StringIO()
            with redirect_stdout(original):
                cli._details("Sample", old.results[0])
            self.assertIn("Player 3 died.", original.getvalue())

            actors[0]["name"], actors[1]["name"], actors[2]["name"] = "Test <A> & B", "", "Other pull"
            service.import_report(db, api, "Sample", fight_id=1)
            current = service.results_for(db, "Sample")
            pages.assert_called_once()
            result = current.results[0]
            self.assertEqual(result["player_names"], {3: "Test <A> & B"})
            self.assertEqual(result["knowledge_revision"], old.results[0]["knowledge_revision"])
            out = io.StringIO()
            with redirect_stdout(out):
                cli._details("Sample", result)
            self.assertIn("Test <A> & B died.", out.getvalue())
            self.assertNotIn("Player 3", out.getvalue())
            self.assertIn("Player 4 died.", out.getvalue())
            self.assertIn("Sample/fight 1/event 1", out.getvalue())

            # A later redaction or shared alias must replace the old identity.
            actors[0]["name"] = actors[1]["name"] = "Anonymous"
            service.import_report(db, api, "Sample", fight_id=1)
            redacted_report = service.results_for(db, "Sample")
            out = io.StringIO()
            with redirect_stdout(out):
                cli._details("Sample", redacted_report.results[0])
            redacted = out.getvalue()
            self.assertIn("Anonymous (actor 3) died.", redacted)
            self.assertIn("Anonymous (actor 4) died.", redacted)
            self.assertNotIn("Test <A>", redacted)
            pages.assert_called_once()

    def test_overviews_keep_wipe_totals_and_pull_findings(self):
        base = {"encounter": "Arena", "deaths": 0, "engine_version": "1", "knowledge_revision": "a"}
        results = [
            {**base, "pull": 1, "outcome": "wipe", "summary": "Wipe.", "wipe_sequence": {"kind": "wipe_call"}},
            {**base, "pull": 2, "outcome": "wipe", "summary": "Wipe. Cause unknown."},
            {**base, "pull": 3, "outcome": "incomplete", "summary": "Incomplete."},
            {**base, "pull": 4, "outcome": "clear", "summary": "Clear."},
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            cli._overview("Sample", results, 4)
        document = cli.render_report("Sample", service.ReportReview(results, [], 4))
        self.assertIn("<dt>Wipes</dt><dd>2</dd>", document)
        self.assertIn("1 still in progress", document)
        self.assertIn("1 clear, 2 wipes, 1 incomplete", out.getvalue())
        for rendered in (document, out.getvalue()):
            self.assertIn("Wipe called", rendered)
            self.assertIn("Cause unknown.", rendered)
            self.assertNotIn("Wipe evidence", rendered)

    def test_import_reuse_rebuild_and_revisioned_held_out_comparison(self):
        api = SampleAPI()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.sqlite3"
            with Store(path) as db:
                first = service.import_report(db, api, "Sample", fight_id=1)
                alone = service.results_for(db, "Sample", first).results[0]
                self.assertEqual(alone["comparisons"], [])
                all_fights = service.import_report(db, api, "Sample")
                self.assertEqual(len(api.requests), 6)
                review = service.results_for(db, "Sample", all_fights)
                self.assertEqual(review.report_start_ms, 50_000)
                together = review.results
                self.assertNotEqual(alone["knowledge_revision"], together[0]["knowledge_revision"])
                self.assertIn("2 other pulls", together[0]["comparisons"][0]["text"])
                self.assertEqual([r["outcome"] for r in together], ["wipe", "wipe", "clear"])
            with Store(path) as db:
                service.import_report(db, api, "Sample")
                self.assertEqual(api.metadata_requests, 3)
                self.assertEqual(len(api.requests), 6)
                self.assertEqual(service.rebuild(db), 3)
                self.assertEqual(service.results_for(db, "Sample", all_fights).results, together)
                self.assertFalse(db.needs_rebuild(engine.OBSERVATION_VERSION))

    def test_overview_rejects_replacement_generation_with_the_same_pull_ids(self):
        api = SampleAPI()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reports.sqlite"
            with Store(path) as first, Store(path) as second:
                earlier = service.import_report(first, api, "Sample")
                replacement = {**api.report("Sample"), "revision": 2}
                with patch.object(api, "report", return_value=replacement):
                    current = service.import_report(second, api, "Sample")
                with self.assertRaisesRegex(ValueError, "changed after import"):
                    service.results_for(first, "Sample", earlier)
                self.assertEqual(len(service.results_for(first, "Sample", current).results), 3)

    def test_overview_reports_a_pull_expiring_after_import_and_shows_surviving_results(self):
        api = SampleAPI()
        api.fights[0]["inProgress"] = True
        with Store(":memory:") as db:
            selection = service.import_report(db, api, "Sample")
            db.purge_expired(time.time() + 301)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                cli._display(db, "Sample", None, selection)
            self.assertIn("2 of 3 encounter pulls", out.getvalue())
            self.assertIn("1 clear, 1 wipe", out.getvalue())
            self.assertIn("expired or was removed for pulls 1", err.getvalue())
            with self.assertRaisesRegex(ValueError, "Pull 1 is unavailable"):
                service.results_for(db, "Sample", selection, detail=1)

    def test_analyse_fetches_only_encounters_matching_difficulty_and_echo(self):
        api = SampleAPI()
        api.fights[0]["hasEcho"] = True
        api.fights[1]["hasEcho"] = None
        api.fights.append({**api.fights[2], "id": 4, "difficulty": 7})
        api.fights.append({**api.fights[2], "id": 5, "encounterID": 23})
        with patch.object(cli, "credentials", return_value=("sample", "sample")), \
             patch.object(cli, "FFLogsClient", return_value=api), redirect_stdout(io.StringIO()):
            status = cli.main(["analyse", "Sample", "--encounter", "41", "--difficulty", "3",
                               "--no-echo", "--transient"])
        self.assertEqual(status, 0)
        self.assertEqual(api.requests, [(3, 3000), (3, 3050)])

    def test_online_html_and_focused_offline_exports_keep_the_other_pulls_available(self):
        api = SampleAPI()
        for number, fight in enumerate(api.fights, 1):
            fight["name"] = f"Encounter {number}"
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "run.sqlite3"
            args = ["--database", str(db)]
            online = io.StringIO()
            with patch.object(cli, "credentials", return_value=("sample", "sample")), \
                 patch.object(cli, "FFLogsClient", return_value=api), redirect_stdout(online):
                self.assertEqual(cli.main([*args, "analyse", "Sample"]), 0)
            overview = db.parent / "reports" / "Sample.html"
            self.assertIn(str(overview), online.getvalue())
            self.assertNotIn("Encounter 1", online.getvalue())
            self.assertTrue(overview.is_file())

            focused = db.parent / "reports" / "Sample-pull-2.html"
            custom = db.parent / "local.html"
            report_url = "https://www.fflogs.com/reports/Sample"
            for destination, report, options in (
                (focused, f"{report_url}?fight=2", []),
                (custom, f"{report_url}?fight=3", ["--pull", "2", "--output", str(custom)]),
            ):
                with self.subTest(destination=destination), redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main([*args, "analyse", report, "--offline", *options]), 0)
                    document = destination.read_text(encoding="utf-8")
                    self.assertIn("offline", document.lower())
                    self.assertLess(document.index('id="pull-2"'), document.index('id="other-pulls"'))
                    self.assertGreater(document.index('id="pull-3"'), document.index('id="other-pulls"'))
                    for fight in api.fights:
                        self.assertIn(fight["name"], document)
            text = io.StringIO()
            with redirect_stdout(text):
                self.assertEqual(cli.main([*args, "analyse", "Sample", "--offline", "--pull", "2", "--text"]), 0)
            self.assertIn("Recorded events", text.getvalue())
            previous = custom.read_bytes()
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                status = cli.main([*args, "analyse", "Sample", "--offline", "--pull", "9", "--output", str(custom)])
            self.assertNotEqual(status, 0)
            self.assertEqual(custom.read_bytes(), previous)

    def test_html_export_cannot_overwrite_its_database_even_with_an_html_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "data.html"
            with Store(db_path) as db:
                service.import_report(db, SampleAPI(), "Sample")
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                status = cli.main(["--database", str(db_path), "analyse", "Sample",
                                   "--offline", "--output", str(db_path)])
            self.assertNotEqual(status, 0)
            self.assertTrue(err.getvalue().strip())
            with Store(db_path) as db:
                self.assertEqual(db.pulls("Sample"), [("Sample", 1), ("Sample", 2), ("Sample", 3)])

    def test_clearing_repeated_batches_keeps_one_encounter_summary_and_forgets_all_pulls(self):
        class BatchAPI(SampleAPI):
            def report(self, code):
                report = super().report(code)
                index = int(code.removeprefix("PrivateLog"))
                report["startTime"] += index * 10_000
                report["endTime"] += index * 10_000
                report["fights"] = report["fights"][:1]
                report["masterData"]["abilities"].extend([{"name": "Flare", "gameID": 39},
                                                          {"name": "Scorch", "gameID": 94}])
                report["masterData"]["actors"] = [{"id": 3, "subType": "Bard", "name": "Private Performer"}]
                return report

            def event_page(self, code, fight_id, start, end):
                self.requests.append((fight_id, start))
                index = int(code.removeprefix("PrivateLog"))
                events = [{"type": "cast", "abilityGameID": 38, "sourceID": 9, "timestamp": start + 100 + index}]
                if index >= 10:
                    packet = {"abilityGameID": 39, "sourceID": 9, "sourceInstance": 1, "targetID": 3, "packetID": 7}
                    events.extend([
                        {**packet, "type": "cast", "timestamp": start + 200},
                        {**packet, "type": "applydebuff", "abilityGameID": 94,
                         "extraAbilityGameID": 39, "timestamp": start + 201},
                        {**packet, "type": "damage", "amount": 12, "timestamp": start + 202},
                    ])
                return events, None

        api = BatchAPI()
        metadata = api.report("PrivateLog00")
        fight = metadata["fights"][0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raids.db"
            args = ["--database", str(path)]
            archive_states = []
            compacted_sizes = []
            first = {"38": [100, 109]}
            combined = {"38": [100, 119], "39": [200, 200]}
            for batch, expected in ((range(10), first), (range(10, 20), combined), (range(10), combined)):
                with patch.object(cli, "credentials", return_value=("sample", "sample")), \
                        patch.object(cli, "FFLogsClient", return_value=api), redirect_stdout(io.StringIO()):
                    for index in batch:
                        self.assertEqual(cli.main([*args, "analyse", f"PrivateLog{index:02}"]), 0)
                    self.assertEqual(cli.main([*args, "clear"]), 0)
                self.assertFalse(any((path.parent / "reports").iterdir()))
                with closing(sqlite3.connect(path)) as read:
                    for table in ("reports", "observations", "downloads", "pages", "knowledge", "analyses"):
                        self.assertEqual(read.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
                    self.assertEqual(read.execute("SELECT count(*) FROM encounter_knowledge").fetchone()[0], 1)
                with Store(path) as db:
                    archived = db.encounter_knowledge(metadata, fight)
                    self.assertIsNotNone(archived)
                    assert archived is not None
                    ranges = {key: value["first_cast_range_ms"] for key, value in archived["abilities"].items()}
                    self.assertEqual(ranges, expected)
                    self.assertEqual(archived["applied_statuses"], [[39, 94]] if "39" in expected else [])
                    archive_states.append(archived)
                compacted_sizes.append(path.stat().st_size)
                compacted = path.read_bytes()
                self.assertFalse(b"PrivateLog" in compacted or b"Private Performer" in compacted)
                error = io.StringIO()
                with redirect_stderr(error):
                    self.assertEqual(cli.main([*args, "analyse", "PrivateLog00", "--offline"]), 1)
                self.assertIn("online", error.getvalue())

            self.assertEqual(archive_states[1], archive_states[2])
            self.assertEqual(compacted_sizes[1], compacted_sizes[2])
            with Store(path) as db:
                service.import_report(db, api, "PrivateLog20")
                review = service.results_for(db, "PrivateLog20")
                ability = next(row for row in review.results[0]["encounter_history"]["abilities"]
                               if row["ability_id"] == 38)
                self.assertEqual((ability["current_cast_ms"], ability["first_cast_range_ms"]), (120, [100, 119]))
                applied, = review.results[0]["encounter_history"]["applied_statuses"]
                self.assertEqual((applied["attack_id"], applied["status_id"]), (39, 94))
                self.assertIn("Encounter knowledge", cli.render_report("PrivateLog20", review))
            self.assertEqual(len(api.requests), 31)

    def test_extractor_upgrade_only_requires_downloads_for_the_requested_variant(self):
        api = SampleAPI()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raids.db"
            args = ["--database", str(path), "analyse"]
            with Store(path) as db, patch.object(engine, "OBSERVATION_VERSION", "legacy"):
                service.import_report(db, api, "Archived")
                # Version 2 could keep observations after discarding their raw pages.
                with closing(sqlite3.connect(path)) as old, old:
                    old.execute("PRAGMA foreign_keys = ON")
                    old.execute("DELETE FROM downloads")
                service.results_for(db, "Archived")
                service.import_report(db, api, "Downloaded")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main([*args, "Downloaded", "--offline"]), 0)
                error = io.StringIO()
                with redirect_stderr(error):
                    self.assertEqual(cli.main([*args, "Archived", "--offline"]), 1)
                self.assertIn("online", error.getvalue())
                with patch.object(cli, "credentials", return_value=("sample", "sample")), \
                        patch.object(cli, "FFLogsClient", return_value=api):
                    self.assertEqual(cli.main([*args, "NewReport"]), 0)
                    with Store(path) as db:
                        self.assertEqual(db.observation("Downloaded", 1)["observation_version"], engine.OBSERVATION_VERSION)
                        self.assertEqual(db.observation("Archived", 1)["observation_version"], "legacy")
                    self.assertEqual(cli.main([*args, "Archived"]), 0)
                    self.assertEqual(cli.main([*args, "Archived", "--offline"]), 0)
            with Store(path) as db:
                self.assertFalse(db.needs_rebuild(engine.OBSERVATION_VERSION))
                _, knowledge = service.knowledge_for(db, db.variant("Archived", 1))
                self.assertEqual(knowledge["pull_count"], 3)

    def test_upgraded_peers_join_the_comparison_before_the_first_pull_is_analysed(self):
        api = SampleAPI()
        current_variant = service.variant_key

        def earlier_variant(report, fight):
            key = current_variant(report, fight)
            return key + "/clear" if fight["kill"] else key

        with Store(":memory:") as fresh, Store(":memory:") as upgraded:
            service.import_report(fresh, api, "Sample")
            expected = service.results_for(fresh, "Sample").results
            with patch.object(engine, "OBSERVATION_VERSION", "earlier"), \
                    patch.object(service, "variant_key", side_effect=earlier_variant):
                service.import_report(upgraded, api, "Sample")
                earlier = service.results_for(upgraded, "Sample").results
                self.assertNotEqual(earlier[0]["knowledge_revision"], earlier[-1]["knowledge_revision"])

            first = service.results_for(upgraded, "Sample", detail=1).results
            self.assertEqual(first, expected[:1])
            self.assertEqual(service.results_for(upgraded, "Sample").results, expected)

    def test_clear_removes_default_exports_and_preserves_unrelated_html_and_custom_copies(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raids.db"
            args = ["--database", str(path)]
            offline = [*args, "analyse", "Sample", "--offline"]
            with Store(path) as db:
                service.import_report(db, SampleAPI(), "Sample")
            overview = path.parent / "reports" / "Sample.html"
            focused = path.parent / "reports" / "Sample-pull-2.html"
            unrelated = path.parent / "reports" / "Other.html"
            custom = path.parent / "my-export.html"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(offline), 0)
                self.assertEqual(cli.main([*offline, "--pull", "2"]), 0)
                self.assertEqual(cli.main([*offline, "--output", str(custom)]), 0)
                self.assertTrue(overview.is_file())
                self.assertTrue(focused.is_file())
                unrelated.write_text("<html>Guild notes</html>")
                exported = custom.read_bytes()
                self.assertEqual(cli.main([*args, "clear"]), 0)
            self.assertFalse(overview.exists())
            self.assertFalse(focused.exists())
            self.assertEqual(unrelated.read_text(), "<html>Guild notes</html>")
            self.assertEqual(custom.read_bytes(), exported)

    def test_failed_html_cleanup_keeps_saved_evidence_for_a_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raids.db"
            args = ["--database", str(path), "clear"]
            api = SampleAPI()
            report = api.report("Sample")
            fight = report["fights"][0]
            with Store(path) as db:
                service.import_report(db, api, "Sample")
                service.results_for(db, "Sample")
            error = io.StringIO()
            with patch.object(cli, "clear_reports", side_effect=PermissionError("read-only export")), \
                    redirect_stderr(error):
                self.assertEqual(cli.main(args), 1)
            self.assertIn("read-only export", error.getvalue())
            with Store(path) as db:
                self.assertEqual(db.pulls(), [("Sample", 1), ("Sample", 2), ("Sample", 3)])
                self.assertEqual(len(list(db.raw_events("Sample", 2))), 1)
                self.assertIsNone(db.encounter_knowledge(report, fight))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(args), 0)
            with Store(path) as db:
                self.assertEqual(db.pulls(), [])
                self.assertEqual(db.rebuildable_pulls(), [])
                self.assertIsNotNone(db.encounter_knowledge(report, fight))

    def test_failed_compaction_reports_committed_cleanup_and_allows_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raids.db"
            args = ["--database", str(path), "clear"]
            api = SampleAPI()
            report = api.report("Sample")
            with Store(path) as db:
                service.import_report(db, api, "Sample")
                service.results_for(db, "Sample")
                variant = db.variant("Sample", 1)
                revision, _ = service.knowledge_for(db, variant)
            error = io.StringIO()
            with patch.object(Store, "compact", side_effect=StorageError("database is busy")), \
                    redirect_stderr(error), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(args), 1)
            self.assertIn("compaction", error.getvalue().lower())
            self.assertIn("database is busy", error.getvalue())
            with Store(path) as db:
                self.assertEqual(db.rebuildable_pulls(), [])
                self.assertIsNone(db.cached_analysis("Sample", 1, engine.ENGINE_VERSION, revision))
                self.assertIsNone(db.cached_knowledge(variant, engine.ENGINE_VERSION, revision))
                self.assertEqual(db.pulls(), [])
                self.assertIsNotNone(db.encounter_knowledge(report, report["fights"][0]))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(args), 0)

    def test_invalid_database_stops_clear_before_it_touches_the_reports_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notes.db"
            path.write_bytes(b"Unrelated notes")
            with patch.object(cli, "clear_reports") as remove, redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["--database", str(path), "clear"]), 1)
            remove.assert_not_called()
            self.assertEqual(path.read_bytes(), b"Unrelated notes")

    def test_cli_automatic_transient_processing_when_pages_forbid_storage(self):
        api = SampleAPI()
        api.page_cache_control = "no-store"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.sqlite3"
            out, err = io.StringIO(), io.StringIO()
            with patch.object(cli, "credentials", return_value=("sample", "sample")), \
                 patch.object(cli, "FFLogsClient", return_value=api), \
                 redirect_stdout(out), redirect_stderr(err):
                status = cli.main(["--database", str(path), "analyse", "Sample"])
            self.assertEqual(status, 0)
            self.assertIn("1 clear, 2 wipes", out.getvalue())
            self.assertIn("in memory", err.getvalue())
            self.assertEqual(list(path.parent.rglob("*.html")), [])
            with Store(path) as db:
                self.assertIsNone(db.report("Sample"))
                self.assertEqual(db.pulls(), [])

    def test_explicit_export_from_memory_observes_response_restrictions(self):
        api = SampleAPI()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory-only.sqlite3"
            page = Path(directory) / "review.html"
            args = ["--database", str(database), "analyse", "Sample", "--transient", "--output", str(page)]
            with patch.object(cli, "credentials", return_value=("sample", "sample")), \
                 patch.object(cli, "FFLogsClient", return_value=api), \
                 redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(args), 0)
                exported = page.read_bytes()
                self.assertIn(b"Sample", exported)
                api.page_cache_control = "no-store"
                self.assertNotEqual(cli.main(args), 0)
                self.assertEqual(page.read_bytes(), exported)
            self.assertFalse(database.exists())
