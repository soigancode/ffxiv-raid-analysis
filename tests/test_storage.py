import os
import sqlite3
import stat
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from raid_analysis import engine
from raid_analysis.storage import ClearResult, StorageError, Store


def publish(store, code, fight_id, value, *, variant="v"):
    observation = {"report_code": code, "fight_id": fight_id, "value": value}
    store.begin_pull(code, fight_id, {"source": value}, 0, refresh=True)
    store.stage_page(code, fight_id, 0, [{"value": value}], None)
    store.finish_pull(code, fight_id, variant, observation)
    return observation


def publish_cast(store, code, cast_ms=400, *, ability=42, echo: bool | None = False, in_progress=False,
                 page_expiry=None, report_expiry=None, old_format=False):
    fight = {"id": 2, "encounterID": 3, "difficulty": 7, "hasEcho": echo, "size": 1,
             "startTime": 1000, "endTime": 3000, "friendlyPlayers": [8], "enemyNPCs": [{"id": 9}],
             "kill": True, "inProgress": in_progress}
    report = {"code": code, "startTime": 10000, "revision": 1, "fights": [fight],
              "masterData": {"gameVersion": 1, "abilities": [{"gameID": ability, "name": "Test ability"}]}}
    store.reconcile_report(code, report, expires_at=report_expiry)
    events = [{"type": "cast", "sourceID": 9, "abilityGameID": ability, "timestamp": 1000 + cast_ms}]
    observation = engine.observe(report, fight, events)
    if old_format:
        observation = {"report_code": code, "fight_id": 2, "observation_version": "old"}
    store.begin_pull(code, 2, {"fight": fight}, 1000, expires_at=page_expiry)
    store.stage_page(code, 2, 1000, events, None)
    store.finish_pull(code, 2, "v", observation)
    return report, fight


class StorageTests(unittest.TestCase):
    def test_clear_keeps_only_encounter_facts_and_stops_interrupted_imports(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            with Store(path) as importer, Store(path) as db, closing(sqlite3.connect(path)) as read:
                # The first generation belongs to an interrupted importer on another connection.
                importer.begin_pull("A", 1, {}, 0)
                importer.stage_page("A", 1, 0, [{"partial": True}], 10)
                report, fight = publish_cast(db, "B")
                revision = db.revision("v")
                db.save_analysis("B", 2, "1", revision, {"wipe": True})
                db.save_knowledge("v", "1", revision, {"count": 1})

                inode = path.stat().st_ino
                schema = read.execute("SELECT type, name, sql FROM sqlite_schema ORDER BY name").fetchall()
                self.assertEqual(db.clear(), ClearResult(1, 0, 0, 0))
                self.assertEqual(db.clear(), ClearResult(1, 0, 0, 0))
                self.assertEqual(path.stat().st_ino, inode)
                self.assertEqual(read.execute("SELECT type, name, sql FROM sqlite_schema ORDER BY name").fetchall(),
                                 schema)
                for table in ("downloads", "pages", "analyses", "reports", "observations", "knowledge"):
                    with self.subTest(table=table):
                        self.assertEqual(read.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))
                history = db.encounter_knowledge(report, fight)
                self.assertEqual(history, {"abilities": {"42": {"first_cast_range_ms": [400, 400],
                                                               "first_damage_range_ms": None}},
                                           "applied_statuses": [], "expanding_circles": {}})
                with self.assertRaisesRegex(StorageError, "No complete download"):
                    db.raw_events("B", 2)
                self.assertEqual(db.rebuildable_pulls(), [])
                db.begin_pull("A", 1, {}, 0)
                with self.assertRaisesRegex(StorageError, "changed"):
                    importer.stage_page("A", 1, 0, [{"stale": True}], None)
                publish(db, "A", 1, "fresh")
            with Store(path) as reopened:
                self.assertEqual(list(reopened.raw_events("A", 1)), [{"value": "fresh"}])
                self.assertEqual(reopened.pulls(), [("A", 1)])
                self.assertEqual(reopened.encounter_knowledge(report, fight), history)
                self.assertEqual(reopened.rebuildable_pulls(), [("A", 1)])

    def test_clear_rolls_back_both_downloads_and_results_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            with Store(path) as db, closing(sqlite3.connect(path)) as connection:
                db.reconcile_report("A", {"revision": 1})
                original = publish(db, "A", 1, "seen")
                report, fight = publish_cast(db, "Eligible")
                revision = db.revision("v")
                db.save_analysis("A", 1, "1", revision, {"wipe": True})
                db.save_knowledge("v", "1", revision, {"count": 1})
                db.begin_pull("A", 2, {}, 0)
                db.stage_page("A", 2, 0, [], 10)
                connection.execute("""CREATE TRIGGER simulate_failure BEFORE DELETE ON analyses
                                      BEGIN SELECT RAISE(ABORT, 'cannot delete analysis'); END""")
                with self.assertRaisesRegex(sqlite3.IntegrityError, "cannot delete analysis"):
                    db.clear()
                self.assertEqual(db.report("A"), {"revision": 1})
                self.assertEqual(list(db.raw_events("A", 1)), [{"value": "seen"}])
                self.assertEqual(db.observation("A", 1), original)
                self.assertIsNone(db.encounter_knowledge(report, fight))
                self.assertEqual(db.cached_analysis("A", 1, "1", revision), {"wipe": True})
                self.assertEqual(db.cached_knowledge("v", "1", revision), {"count": 1})
                self.assertEqual(db.pending_cursor("A", 2), 10)

    def test_clear_excludes_limited_sources_and_separates_encounter_settings(self):
        deadline = time.time() + 300
        with Store(":memory:") as db:
            report, fight = publish_cast(db, "First", cast_ms=100)
            publish_cast(db, "Second", cast_ms=600)
            echo_report, echo_fight = publish_cast(db, "Echo", ability=52, echo=True)
            publish_cast(db, "Mutable", ability=61, in_progress=True)
            publish_cast(db, "PageDeadline", ability=62, page_expiry=deadline)
            publish_cast(db, "MetadataDeadline", ability=63, report_expiry=deadline)
            publish_cast(db, "UnknownEcho", ability=64, echo=None)
            self.assertEqual(db.clear(), ClearResult(2, 3, 1, 0))
            facts = db.encounter_knowledge(report, fight)
            assert facts is not None
            self.assertEqual(facts["abilities"], {"42": {"first_cast_range_ms": [100, 600],
                                                         "first_damage_range_ms": None}})
            echo_facts = db.encounter_knowledge(echo_report, echo_fight)
            assert echo_facts is not None
            self.assertEqual(set(echo_facts["abilities"]), {"52"})
            self.assertIsNone(db.encounter_knowledge(report, {**fight, "hasEcho": None}))
            publish_cast(db, "Second", cast_ms=600)
            self.assertEqual(db.clear(), ClearResult(2, 0, 0, 0))
            self.assertEqual(db.encounter_knowledge(report, fight), facts)

    def test_v1_and_v2_migrations_keep_working_data_until_explicit_clear(self):
        for version in (1, 2):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "old.sqlite"
                with Store(path) as db:
                    report, fight = publish_cast(db, "Current")
                    publish_cast(db, "NeedsExtraction", ability=43, old_format=True)
                    publish_cast(db, "Finite", ability=44, page_expiry=time.time() + 300)
                with closing(sqlite3.connect(path)) as old:
                    old.execute("DROP TABLE encounter_knowledge")
                    if version == 1:
                        old.execute("ALTER TABLE observations DROP COLUMN expires_at")
                    else:
                        # Reproduce the page-less v2 state of a database previously cleared.
                        old.execute("UPDATE observations SET payload=json_set(payload, '$.observation_version', '22') "
                                    "WHERE code='Current'")
                        old.execute("UPDATE observations SET expires_at=? WHERE code='Finite'",
                                    (time.time() + 300,))
                        old.execute("DELETE FROM pages WHERE generation IN "
                                    "(SELECT generation FROM downloads WHERE code!='NeedsExtraction')")
                        old.execute("DELETE FROM downloads WHERE code!='NeedsExtraction'")
                    old.execute(f"PRAGMA user_version={version}")
                    old.commit()
                with Store(path) as db:
                    self.assertEqual(len(db.pulls()), 3)
                    self.assertIsNone(db.encounter_knowledge(report, fight))
                    self.assertEqual(db.clear(), ClearResult(1, 1, 0, 0))
                    facts = db.encounter_knowledge(report, fight)
                    assert facts is not None
                    self.assertEqual(set(facts["abilities"]), {"42", "43"})
                    self.assertEqual(db.pulls(), [])

    def test_clear_archives_previous_observations_without_their_original_pages(self):
        for version in ("23", "24", "25", "26", "27", "28", "29"):
            with self.subTest(version=version), Store(":memory:") as db:
                report, fight = publish_cast(db, "Prior")
                db._db.execute("UPDATE observations SET payload=json_set(payload, '$.observation_version', ?)",
                               (version,))
                db._db.execute("DELETE FROM downloads")
                self.assertEqual(db.clear(), ClearResult(1, 0, 0, 0))
                facts = db.encounter_knowledge(report, fight)
                assert facts is not None
                self.assertEqual(facts["abilities"]["42"]["first_cast_range_ms"], [400, 400])
                self.assertEqual(db.pulls(), [])

    def test_stale_observation_without_pages_is_counted_and_removed(self):
        with Store(":memory:") as db:
            report, fight = publish_cast(db, "NoSource", old_format=True)
            db._db.execute("DELETE FROM downloads")
            self.assertEqual(db.clear(), ClearResult(0, 0, 0, 1))
            self.assertIsNone(db.encounter_knowledge(report, fight))
            self.assertEqual(db.pulls(), [])

    def test_inconsistent_current_evidence_aborts_clear_before_any_sources_are_lost(self):
        with Store(":memory:") as db:
            report, fight = publish_cast(db, "A")
            publish_cast(db, "B")
            db._db.execute("UPDATE observations SET payload=json_set(payload, '$.fight_id', 7) WHERE code='B'")
            with self.assertRaisesRegex(StorageError, "disagrees with its report metadata"):
                db.clear()
            self.assertIsNone(db.encounter_knowledge(report, fight))
            self.assertEqual(db.rebuildable_pulls(), [("A", 2), ("B", 2)])

    def test_compact_releases_disk_space_after_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.sqlite"
            large = "x" * (512 * 1024)
            observation = {"report_code": "A", "fight_id": 1, "value": "retained"}
            with Store(path) as db:
                db.begin_pull("A", 1, {}, 0)
                db.stage_page("A", 1, 0, [{"log": large}], None)
                db.finish_pull("A", 1, "v", observation)
                revision = db.revision("v")
                db.save_analysis("A", 1, "1", revision, {"detail": large})
                db.save_knowledge("v", "1", revision, {"count": 1})
            size = path.stat().st_size
            with Store(path) as db:
                db.clear()
                db.compact()
                db.compact()
                self.assertGreater(size - path.stat().st_size, len(large))
                wal = Path(str(path) + "-wal")
                self.assertTrue(not wal.exists() or wal.stat().st_size == 0)
                self.assertEqual(db.pulls(), [])
                self.assertIsNone(db.cached_knowledge("v", "1", revision))

    def test_compact_reports_a_pinned_wal_and_can_be_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.sqlite"
            with Store(path) as db, closing(sqlite3.connect(path)) as reader:
                db._db.execute("PRAGMA busy_timeout=1")
                publish(db, "A", 1, "seen")
                reader.execute("BEGIN")
                reader.execute("SELECT generation FROM downloads").fetchall()
                db.clear()
                with self.assertRaisesRegex(StorageError, "run clear again"):
                    db.compact()
                reader.rollback()
                db.compact()
                self.assertEqual(db.pulls(), [])

    @unittest.skipUnless(os.name == "posix", "POSIX file mode check")
    def test_new_cache_and_journals_are_private_and_existing_modes_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o750)
            path = root / "cache" / "nested" / "raid.sqlite"
            with Store(path) as db:
                publish(db, "A", 1, "seen")
                for parent in (root / "cache", path.parent):
                    self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)
                for item in path.parent.iterdir():
                    self.assertEqual(stat.S_IMODE(item.stat().st_mode), 0o600)
            path.chmod(0o640)
            with Store(path):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o750)

    def test_interrupted_refresh_resumes_and_keeps_published_copy_until_promotion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            with Store(path) as db:
                old = publish(db, "A", 1, "first")
                self.assertFalse(db.begin_pull("A", 1, {"source": "first"}, 0))
                db.begin_pull("A", 1, {"source": "second"}, 0)
                db.stage_page("A", 1, 0, [{"a": 1}, {"a": 1}], 50)
                with self.assertRaisesRegex(StorageError, "incomplete"):
                    db.finish_pull("A", 1, "v", old)

            with Store(path) as db:
                self.assertEqual(db.observation("A", 1), old)
                self.assertEqual(list(db.raw_events("A", 1)), [{"value": "first"}])
                self.assertTrue(db.begin_pull("A", 1, {"source": "second"}, 0))
                self.assertEqual(db.pending_cursor("A", 1), 50)
                db.stage_page("A", 1, 50, [{"a": 2}], None)
                with self.assertRaisesRegex(StorageError, "Unexpected event cursor"):
                    db.stage_page("A", 1, 50, [{"a": 2}], None)
                self.assertEqual(list(db.staged_events("A", 1)), [{"a": 1}, {"a": 1}, {"a": 2}])
                db.finish_pull("A", 1, "v", {**old, "value": "second"})
                self.assertEqual(list(db.raw_events("A", 1)), [{"a": 1}, {"a": 1}, {"a": 2}])

    def test_caches_survive_identical_import_and_reject_cross_revision_publication(self):
        with Store(":memory:") as db:
            original = publish(db, "A", 1, "seen")
            revision, evidence = db.learning_input("v")
            self.assertEqual(evidence, [("A", 1, original)])
            db.save_knowledge("v", "1", revision, {"count": 1})
            db.save_analysis("A", 1, "1", revision, {"wipe": True})

            publish(db, "A", 1, "seen")
            publish(db, "B", 2, "unrelated", variant="other")
            self.assertEqual(db.cached_analysis("A", 1, "1", revision), {"wipe": True})
            self.assertEqual(db.cached_knowledge("v", "1", revision), {"count": 1})
            self.assertIsNone(db.cached_analysis("A", 1, "2", revision))

            publish(db, "B", 3, "new")
            self.assertNotEqual(db.revision("v"), revision)
            self.assertIsNone(db.cached_analysis("A", 1, "1", revision))
            self.assertIsNone(db.cached_knowledge("v", "1", revision))
            with self.assertRaisesRegex(StorageError, "Evidence changed"):
                db.save_analysis("A", 1, "1", revision, {"obsolete": True})

    def test_offline_rebuild_rolls_back_all_changes_if_an_extractor_fails(self):
        with Store(":memory:") as db:
            old = publish(db, "A", 1, 10)
            publish(db, "A", 2, 20)
            revision = db.revision("v")

            def faulty_extraction():
                yield "A", 1, "new_variant", {**old, "value": 99}
                raise ValueError("unsupported event")

            with self.assertRaisesRegex(ValueError, "unsupported event"):
                db.replace_observations(faulty_extraction())
            self.assertEqual(db.revision("v"), revision)
            self.assertEqual(db.learning_input("new_variant")[1], [])

            def extraction():
                for code, fight_id in db.pulls():
                    (event,) = db.raw_events(code, fight_id)
                    yield code, fight_id, "new_variant", {
                        "report_code": code, "fight_id": fight_id, "new_value": event["value"]
                    }

            db.replace_observations(extraction())
            self.assertEqual(db.learning_input("v")[1], [])
            self.assertEqual(db.observation("A", 2)["new_value"], 20)

    def test_upstream_revision_retires_evidence_and_stops_an_older_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            with Store(path) as first, Store(path) as second:
                old = {"code": "A", "revision": 1, "segments": 5, "fights": [{"id": 1}]}
                first.reconcile_report("A", old)
                publish(first, "A", 1, "old generation")
                publish(first, "B", 2, "other report")
                revision = first.revision("v")
                first.save_analysis("B", 2, "1", revision, {"sample": 1})
                first.begin_pull("A", 1, {"report": old}, 0, refresh=True)

                new = {**old, "revision": 2, "segments": 1}
                second.reconcile_report("A", new)
                second.begin_pull("A", 1, {"report": new}, 0)
                with self.assertRaisesRegex(StorageError, "changed"):
                    first.stage_page("A", 1, 0, [{"stale": True}], None)
                with self.assertRaisesRegex(StorageError, "changed"):
                    first.begin_pull("A", 1, {"report": old}, 0)
                with self.assertRaisesRegex(StorageError, "stale"):
                    first.reconcile_report("A", old)
                self.assertEqual(first.pulls(), [("B", 2)])
                self.assertIsNone(first.cached_analysis("B", 2, "1", revision))

    def test_unsupported_existing_database_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "future.sqlite"
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA user_version = 99")
            connection.close()
            with self.assertRaisesRegex(StorageError, "schema 99"):
                Store(path)

    def test_metadata_corrections_retract_only_the_affected_pulls(self):
        fights = [{"id": 1, "kill": False}, {"id": 2, "kill": False}]
        original = {"revision": 1, "fights": fights, "masterData": {"ability": "Original"}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local.sqlite"
            with Store(path) as first, Store(path) as second:
                first.reconcile_report("A", original)
                for fight in fights:
                    publish(first, "A", fight["id"], "observed")
                updated = {**original, "fights": [fights[0], {**fights[1], "kill": True}]}
                second.reconcile_report("A", updated)
                self.assertEqual(first.pulls(), [("A", 1)])
                with self.assertRaisesRegex(StorageError, "changed"):
                    first.begin_pull("A", 2, {"report": original, "fight": fights[1]}, 0)
                second.reconcile_report("A", {**updated, "masterData": {"ability": "Corrected"}})
                self.assertEqual(first.pulls(), [])
                with self.assertRaisesRegex(StorageError, "changed"):
                    first.begin_pull("A", 1, {"report": original, "fight": fights[0]}, 0)

    def test_report_snapshot_publishes_caches_together(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            with Store(path) as writer, Store(path) as reader:
                publish(writer, "A", 1, "seen")
                revision = writer.revision("v")
                with self.assertRaisesRegex(ValueError, "missing field"):
                    with writer.analysis_snapshot():
                        writer.save_knowledge("v", "1", revision, {"result": True})
                        self.assertIsNone(reader.cached_knowledge("v", "1", revision))
                        raise ValueError("missing field")
                self.assertIsNone(writer.cached_knowledge("v", "1", revision))

    def test_expiry_is_applied_between_snapshots(self):
        deadline = time.time() + 300
        with Store(":memory:") as db:
            db.reconcile_report("A", {"revision": 1}, expires_at=deadline)
            observation = publish(db, "A", 1, "seen")
            with db.analysis_snapshot():
                with patch("raid_analysis.storage.time.time", return_value=deadline), db.analysis_snapshot():
                    self.assertEqual(db.observation("A", 1), observation)
            with patch("raid_analysis.storage.time.time", return_value=deadline), db.analysis_snapshot():
                self.assertEqual(db.pulls(), [])

    def test_transient_observations_share_learning_and_are_retired_on_revision(self):
        metadata = {"revision": 1, "fights": [{"id": 1}]}
        obs = {"report_code": "A", "fight_id": 1, "observation_version": "1"}
        with Store(":memory:") as db:
            db.reconcile_report("A", metadata)
            db.record_transient_pull("A", 1, "v", obs)
            self.assertEqual(db.learning_input("v")[1], [("A", 1, obs)])
            self.assertFalse(db.needs_rebuild("1"))
            self.assertTrue(db.needs_rebuild("2"))
            db.reconcile_report("A", {**metadata, "revision": 2})
            self.assertEqual(db.pulls(), [])
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / "local.sqlite") as db:
                with self.assertRaisesRegex(StorageError, "in-memory"):
                    db.record_transient_pull("A", 1, "v", obs)

    def test_page_deadline_evicts_derived_knowledge_while_idle_stage_expires_independently(self):
        with Store(":memory:") as db:
            now = time.time()
            db.reconcile_report("A", {"revision": 1})
            db.begin_pull("A", 1, {}, 0, expires_at=now + 500)
            db.restrict_expiry("A", 1, now + 120)
            db.restrict_expiry("A", 1, now + 300)
            db.stage_page("A", 1, 0, [], None)
            db.finish_pull("A", 1, "v", {"fight_id": 1, "report_code": "A"})
            publish(db, "B", 1, "indefinite")
            db.begin_pull("B", 1, {"refresh": True}, 0)
            revision = db.revision("v")
            db.save_analysis("B", 1, "1", revision, {"seen": True})
            db.purge_expired(now + 120)
            self.assertIsNone(db.report("A"))
            self.assertIsNone(db.cached_analysis("B", 1, "1", revision))
            db.purge_expired(now + 2 * 86_400)
            self.assertEqual(db.pulls(), [("B", 1)])
            with self.assertRaisesRegex(StorageError, "changed"):
                db.pending_cursor("B", 1)

    def test_metadata_deadline_and_visibility_revocation_remove_all_dependent_evidence(self):
        with Store(":memory:") as db:
            now = time.time()
            db.reconcile_report("A", {"revision": 1}, expires_at=now + 300)
            publish(db, "A", 1, "limited")
            db.reconcile_report("B", {"revision": 1})
            publish(db, "B", 2, "public")
            db.purge_expired(now + 300)
            self.assertEqual(db.pulls(), [("B", 2)])
            db.begin_pull("B", 3, {}, 0)
            db.forget_report("B")
            self.assertIsNone(db.report("B"))
            self.assertEqual(db.pulls(), [])
            with self.assertRaisesRegex(StorageError, "changed"):
                db.pending_cursor("B", 3)
