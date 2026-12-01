import os
import unittest
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import patch

from raid_analysis.reporting.exports import REPORT_PROLOGUE, clear_reports, write_html
from raid_analysis.reporting.html_report import render_report
from raid_analysis.service import ReportReview


_EARLY_REPORT = """<!doctype html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'">
<title>Training · Sample · FFXIV Raid Analysis</title><style></style></head><body></body></html>"""


class ReportExportsTests(unittest.TestCase):
    def test_only_direct_generated_reports_are_removed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "reports"
            original = render_report("Sample", ReportReview([], [], 0))
            self.assertTrue(original.startswith(REPORT_PROLOGUE))
            write_html(directory / "old-interactive.html", original.replace(REPORT_PROLOGUE, "<!doctype html>\n", 1))
            long_title = original.replace("<title>", "<title>" + "T" * 20_000).replace("Content-Security-Policy", "example")
            write_html(directory / "custom-name.HTM", long_title)
            write_html(directory / "Sample-pull-3.html", _EARLY_REPORT.replace("\n", "\r\n"))
            kept = {
                directory / "Sample.html": "<title>Training · Sample · FFXIV Raid Analysis</title>",
                directory / "wrong-policy.htm": _EARLY_REPORT.replace("default-src 'none'", "default-src 'self'"),
                directory / "foreign.html": _EARLY_REPORT.replace("FFXIV Raid Analysis", "My Notes"),
                directory / "notes.txt": original,
                directory / "nested" / "report.html": original,
                root / "custom.html": original,
            }
            for path, content in kept.items():
                write_html(path, content)
            self.assertEqual(clear_reports(directory), 3)
            self.assertFalse((directory / "custom-name.HTM").exists())
            self.assertFalse((directory / "old-interactive.html").exists())
            self.assertFalse((directory / "Sample-pull-3.html").exists())
            self.assertEqual({p: p.read_text(encoding="utf-8") for p in kept}, kept)
            self.assertEqual(clear_reports(directory), 0)
            self.assertEqual(clear_reports(root / "absent"), 0)

    def test_refuses_linked_reports_directory_but_accepts_linked_database_parent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "reports"
            real = root / "archive" / "reports"
            external = root / "outside.html"
            write_html(external, _EARLY_REPORT)
            write_html(real / "report.html", _EARLY_REPORT)
            directory.mkdir()
            file_link = directory / "sample.htm"
            file_link.symlink_to(external)
            broken = directory / "missing.html"
            broken.symlink_to(root / "missing")
            alias = root / "alias"
            alias.symlink_to(real.parent, target_is_directory=True)
            self.assertEqual(clear_reports(directory), 0)
            with self.assertRaises(OSError):
                clear_reports(alias)
            self.assertEqual(clear_reports(alias / "reports"), 1)
            self.assertTrue(file_link.is_symlink())
            self.assertTrue(broken.is_symlink())
            self.assertEqual(external.read_text(encoding="utf-8"), _EARLY_REPORT)

    def test_interrupted_writes_can_be_cleared_without_removing_unrelated_temporary_files(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            # A stopped process can leave its written file before publication and cleanup.
            with patch.object(Path, "replace", side_effect=OSError("interrupted")), \
                    patch.object(Path, "unlink", side_effect=PermissionError("cleanup interrupted")):
                with self.assertRaisesRegex(PermissionError, "cleanup interrupted"):
                    write_html(directory / "report.html", REPORT_PROLOGUE + "current report")
            orphan, = directory.iterdir()
            self.assertTrue(orphan.name.startswith(".ffxiv-raid-analysis-"))
            self.assertEqual(orphan.suffix, ".html")
            with NamedTemporaryFile(dir=directory, delete=False) as earlier:
                earlier.write(_EARLY_REPORT.encode("utf-8"))
            with NamedTemporaryFile(dir=directory, delete=False) as unrelated:
                unrelated.write(b"personal notes")
            similarly_named = directory / "tmpPersonalNotes"
            similarly_named.write_text(REPORT_PROLOGUE, encoding="utf-8")
            self.assertEqual(clear_reports(directory), 2)
            self.assertFalse(orphan.exists())
            self.assertFalse(Path(earlier.name).exists())
            self.assertEqual(Path(unrelated.name).read_bytes(), b"personal notes")
            self.assertEqual(similarly_named.read_text(encoding="utf-8"), REPORT_PROLOGUE)

    def test_unlink_failure_is_reported_and_clear_can_be_retried(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            generated = directory / "sample.html"
            write_html(generated, _EARLY_REPORT)
            with patch.object(os, "unlink", side_effect=PermissionError("read-only")):
                with self.assertRaisesRegex(PermissionError, "read-only"):
                    clear_reports(directory)
            self.assertTrue(generated.exists())
            self.assertEqual(clear_reports(directory), 1)

    def test_file_replaced_after_inspection_is_preserved(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "sample.html"
            replacement = directory / "draft.txt"
            write_html(path, _EARLY_REPORT)
            write_html(replacement, "Personal notes")
            original_stat = os.stat

            def replace_before_unlink(target, **kwargs):
                if Path(target).name == path.name and kwargs.get("follow_symlinks") is False:
                    replacement.replace(path)
                return original_stat(target, **kwargs)

            with patch.object(os, "stat", side_effect=replace_before_unlink):
                with self.assertRaisesRegex(OSError, "changed during cleanup"):
                    clear_reports(directory)
            self.assertEqual(path.read_text(encoding="utf-8"), "Personal notes")
            self.assertEqual(clear_reports(directory), 0)

    def test_failed_write_preserves_the_old_export(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "sample.html"
            write_html(path, "old")
            with patch.object(Path, "replace", side_effect=OSError("cannot publish")):
                with self.assertRaisesRegex(OSError, "cannot publish"):
                    write_html(path, "new")
            self.assertEqual(path.read_text(encoding="utf-8"), "old")
            self.assertEqual(list(directory.iterdir()), [path])
