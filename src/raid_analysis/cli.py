"""Analyse FF Logs reports and manage the local cache."""

import argparse
import sqlite3
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from . import service
from .config import credentials
from .fflogs import FFLogsClient, FFLogsError, ReportUnavailable, report_reference
from .reporting.brief import pull_brief
from .reporting.encounter_history import history_lines
from .reporting.exports import clear_reports, write_html
from .reporting.html_report import render_report
from .reporting.radial_report import circle_summary, circle_validation, consequence_text, contact_lines
from .reporting.time_format import elapsed_clock
from .storage import StorageError, Store


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer.")
    return number


def parser() -> argparse.ArgumentParser:
    app = argparse.ArgumentParser(prog="raid-analysis", description=__doc__)
    app.add_argument("--database", type=Path, default=Path("data/raids.sqlite3"),
                     help="SQLite file for encounter knowledge and cached public reports")
    commands = app.add_subparsers(dest="command", required=True)
    analyse = commands.add_parser("analyse", help="analyse a public FF Logs report")
    analyse.add_argument("report", metavar="REPORT", help="report code or FF Logs report URL")
    source = analyse.add_mutually_exclusive_group()
    source.add_argument("--offline", action="store_true", help="use the saved report without contacting FF Logs")
    source.add_argument("--transient", action="store_true",
                        help="analyse online in memory without saving to the database")
    analyse.add_argument("--pull", type=_positive, help="focus on this pull (overrides the fight in a URL)")
    output = analyse.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, metavar="FILE.html",
                        help="write HTML here (default: reports/ beside the database)")
    output.add_argument("--text", action="store_true", help="print the analysis in the terminal")
    filters = analyse.add_argument_group("online pull filters")
    filters.add_argument("--encounter", type=_positive, help="process only this FF Logs encounter ID")
    filters.add_argument("--difficulty", type=_positive, help="require this FF Logs difficulty ID")
    filters.add_argument("--echo", action=argparse.BooleanOptionalAction, default=None,
                         help="require Echo present or absent (unknown flags do not match)")
    commands.add_parser("clear", help="keep encounter knowledge and remove individual logs and reports",
                        description="Save encounter-level patterns, remove all report and pull data and clear "
                                    "generated HTML in reports/ beside the database. Compact the SQLite file.")
    return app


def _overview(code: str, results: list[dict], total: int) -> None:
    print(f"{code} · {len(results)} of {total} encounter pulls")
    for result in results:
        headline, _ = pull_brief(result)
        outcome = result["outcome"].capitalize()
        print(f"  {result['pull']:>3}  {result['encounter']}  {outcome}. {headline}".rstrip())
    outcomes = Counter(result["outcome"] for result in results)
    clears = "clear" if outcomes["clear"] == 1 else "clears"
    wipes_label = "wipe" if outcomes["wipe"] == 1 else "wipes"
    print(f"{outcomes['clear']} {clears}, {outcomes['wipe']} {wipes_label}, "
          f"{outcomes['incomplete']} incomplete, {outcomes['unknown']} undetermined outcomes.")
    coverage = service.wipe_coverage(results)
    if coverage:
        print(coverage)


def _details(code: str, result: dict) -> None:
    print(f"{code} · pull {result['pull']} · {result['encounter']}")
    headline, lines = pull_brief(result)
    print(f"{result['outcome'].capitalize()}. {headline}".rstrip())
    for event in lines:
        print(f"  {elapsed_clock(event.time_ms, precise=True)}  {event.text}")
    if history := result.get("encounter_history"):
        print("Encounter knowledge")
        for line in history_lines(history):
            print(f"  {line}")
    for finding in result.get("radial_findings", []):
        anchor = finding["anchor"]
        print(f"{elapsed_clock(anchor['time_ms'], precise=True)} · Inferred expanding circle · {anchor['name']}")
        print(circle_summary(finding))
        for chain in finding["consequences"]:
            print(f"{consequence_text(chain)}  [{', '.join(chain['evidence'])}]")
        print(circle_validation(finding))
        for at, text, refs in contact_lines(finding, result.get("player_names", {})):
            print(f"  {elapsed_clock(at, precise=True)}  {text}  [{', '.join(refs)}]")
        print(f"  [{', '.join(finding['evidence'])}]")
    if result["deaths"] is not None:
        print(f"Recorded player deaths: {result['deaths']}")
    if result["timeline"]:
        print("Recorded events")
    for event in result["timeline"]:
        description = service.event_text(event, result.get("player_names", {}))
        print(f"  {elapsed_clock(event['time_ms'], precise=True)}  {description}  [{', '.join(event['evidence'])}]")
    timeline = service.mechanic_timeline(result)
    if timeline:
        print("Mechanic timeline")
        for when, text, refs in timeline:
            print(f"  {elapsed_clock(when, precise=True)}  {text}  [{', '.join(refs)}]")
    sequence = result.get("wipe_sequence")
    if sequence:
        print("Wipe sequence")
        for at, text in service.sequence_rows(sequence):
            print(f"  {elapsed_clock(at, precise=True)}  {text}")
        for note in sequence.get("context", [sequence["text"]]):
            print(f"  {note}")
        print(f"  [{', '.join(sequence['evidence'])}]")
    for finding in result.get("overlaps", []):
        print(f"  {elapsed_clock(finding['second_ms'], precise=True)}  Second {finding['name']}")
        for paragraph in service.overlap_text(finding, result.get("player_names", {})):
            print(paragraph)
        print(f"  [{', '.join(finding['evidence'])}]")
    if result["comparisons"]:
        print("Comparisons with other pulls")
    for finding in result["comparisons"]:
        print(f"  {finding['text']}  [{', '.join(finding['evidence'])}]")
    if result["limitations"]:
        print("Unresolved questions")
    for limitation in result["limitations"]:
        print(limitation)
    print(f"Engine {result['engine_version']} · knowledge {result['knowledge_revision'][:12]}")


def _report_path(args: argparse.Namespace) -> Path | None:
    if args.text:
        return None
    path = args.output
    if path is None:
        if args.transient:
            return None
        suffix = f"-pull-{args.pull}" if args.pull is not None else ""
        path = args.database.parent / "reports" / f"{args.report}{suffix}.html"
    if path.suffix.lower() not in (".html", ".htm"):
        raise ValueError("Choose an HTML output file ending in .html or .htm.")
    if path.resolve() == args.database.resolve() or (
            path.exists() and args.database.exists() and path.samefile(args.database)):
        raise ValueError("Choose an HTML output file separate from the evidence database.")
    return path


def _display(db: Store, code: str, detail: int | None, selection: service.ImportedPulls | None = None,
             *, destination: Path | None = None, offline: bool = False) -> int:
    # Keep a concurrent clear on this database ordered with publication of the HTML.
    with db.analysis_snapshot():
        review = service.results_for(db, code, selection, detail=detail if destination is None else None)
        if destination is not None:
            document = render_report(code, review, selected_pull=detail, offline=offline)
            write_html(destination, document)
    if review.unavailable:
        ids = ", ".join(str(pull) for pull in review.unavailable)
        print(f"{code} · evidence expired or was removed for pulls {ids}. "
              f"The summary covers {len(review.results)} available pulls.", file=sys.stderr)
    if destination is not None:
        print(destination.resolve())
    else:
        if offline:
            print("Offline snapshot · FF Logs has not been rechecked.")
        if detail is not None:
            _details(code, review.results[0])
        else:
            _overview(code, review.results, review.total_pulls)
    if notice := review.geometry_notice(detail):
        print(f"{code} · {notice}", file=sys.stderr)
        return 3
    return 0


def _online(args: argparse.Namespace, db: Store, destination: Path | None) -> int:
    client = FFLogsClient(*credentials())
    code = args.report
    try:
        selection = service.import_report(db, client, code, retain=not args.transient,
                                          encounter_id=args.encounter, difficulty=args.difficulty, echo=args.echo,
                                          require_reusable=args.transient and destination is not None)
        return _display(db, code, args.pull, selection, destination=destination)
    except ReportUnavailable:
        db.forget_report(code)
        raise
    except service.TransientResponse as exc:
        db.forget_report(code)
        if args.output is not None:
            raise ValueError(f"{exc} Use --transient for a temporary terminal analysis.") from exc
        print(f"{exc} Analysing {code} in memory.", file=sys.stderr)
        with Store(":memory:") as temporary:
            selection = service.import_report(temporary, client, code, retain=False,
                                              encounter_id=args.encounter, difficulty=args.difficulty, echo=args.echo)
            return _display(temporary, code, args.pull, selection)


def _clear(database: Path) -> None:
    reports = database.parent / "reports"
    if database.exists():
        with Store(database) as db:
            with db.analysis_snapshot():
                saved = db.clear()
                count = clear_reports(reports)
            # SQLite can release disk space only after the deletions have committed.
            try:
                db.compact()
            except (StorageError, sqlite3.Error) as exc:
                raise StorageError(f"Cache cleared and encounter knowledge kept. "
                                   f"Database compaction did not finish ({exc}).") from exc
        noun = "variant" if saved.encounter_contexts == 1 else "variants"
        print(f"Cleared report and pull data. Encounter knowledge in {database} covers "
              f"{saved.encounter_contexts} encounter {noun}.")
        for number, reason in ((saved.skipped_restricted, "unfinished or time-limited evidence"),
                               (saved.skipped_context, "incomplete encounter settings"),
                               (saved.skipped_format, "an older observation format with no event pages")):
            if number:
                unit = "pull" if number == 1 else "pulls"
                print(f"Skipped archiving {number} {unit} with {reason}.", file=sys.stderr)
    else:
        count = clear_reports(reports)
        print(f"No saved database at {database}.")
    unit = "report" if count == 1 else "reports"
    print(f"Removed {count} generated HTML {unit} from {reports}.")


def main(argv: Sequence[str] | None = None) -> int:
    app = parser()
    args = app.parse_args(argv)
    try:
        if args.command == "clear":
            _clear(args.database)
            return 0
        args.report, linked_pull = report_reference(args.report)
        if args.pull is None:
            args.pull = linked_pull
        if args.offline and any(value is not None for value in (args.encounter, args.difficulty, args.echo)):
            app.error("--encounter, --difficulty and --[no-]echo select online imports and cannot be used with --offline.")
        destination = _report_path(args)
        if args.offline and not args.database.is_file():
            raise ValueError(f"No retained database at {args.database}.")
        with Store(":memory:" if args.transient else args.database) as db:
            if args.offline:
                return _display(db, args.report, args.pull, destination=destination, offline=True)
            return _online(args, db, destination)
    except (FFLogsError, StorageError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"raid-analysis: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
