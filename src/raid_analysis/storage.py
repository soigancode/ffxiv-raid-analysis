"""Local evidence storage and revision-checked analysis caches."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain, groupby
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from . import engine
from .mechanics.actor_context import peer_cast_sources
from .mechanics.encounter_knowledge import encounter_context, merge_facts, summarise_cohort

Record = dict[str, Any]
Cursor = int | float
Evidence = tuple[str, int, Record]


class StorageError(RuntimeError):
    """The local data could not be used consistently."""


class DownloadsCleared(StorageError):
    """Only the extracted observations remain available for this pull."""


@dataclass(frozen=True)
class ClearResult:
    encounter_contexts: int
    skipped_restricted: int
    skipped_context: int
    skipped_format: int


_SCHEMA_VERSION = 3
_APPLICATION_ID = int.from_bytes(b"RAID", "big")
_GENERATION_FIELDS = ("revision", "segments", "endTime")
_STAGE_IDLE_SECONDS = 24 * 60 * 60
_ENCOUNTER_SCHEMA = """CREATE TABLE encounter_knowledge (
    context TEXT PRIMARY KEY, payload TEXT NOT NULL
)"""
_SCHEMA = (
    """CREATE TABLE reports (
        code TEXT PRIMARY KEY, metadata TEXT NOT NULL, expires_at REAL
    )""",
    """CREATE TABLE downloads (
        generation INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL, fight_id INTEGER NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('staged', 'complete')),
        source TEXT NOT NULL, first_cursor NUMERIC NOT NULL, next_cursor NUMERIC,
        expires_at REAL, stage_deadline REAL,
        UNIQUE (code, fight_id, state)
    )""",
    """CREATE TABLE pages (
        generation INTEGER NOT NULL REFERENCES downloads ON DELETE CASCADE,
        cursor NUMERIC NOT NULL, events TEXT NOT NULL,
        PRIMARY KEY (generation, cursor)
    )""",
    """CREATE TABLE observations (
        code TEXT NOT NULL, fight_id INTEGER NOT NULL, variant TEXT NOT NULL,
        payload TEXT NOT NULL, digest TEXT NOT NULL,
        observation_version TEXT GENERATED ALWAYS AS (json_extract(payload, '$.observation_version')) STORED,
        expires_at REAL,
        PRIMARY KEY (code, fight_id)
    )""",
    "CREATE INDEX observations_by_variant ON observations (variant, code, fight_id)",
    """CREATE TABLE knowledge (
        variant TEXT PRIMARY KEY, engine TEXT NOT NULL, revision TEXT NOT NULL,
        payload TEXT NOT NULL
    )""",
    """CREATE TABLE analyses (
        code TEXT NOT NULL, fight_id INTEGER NOT NULL,
        engine TEXT NOT NULL, revision TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (code, fight_id),
        FOREIGN KEY (code, fight_id) REFERENCES observations ON DELETE CASCADE
    )""",
    _ENCOUNTER_SCHEMA,
)


def _encode(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _valid_cursor(cursor: Cursor) -> bool:
    return type(cursor) in (int, float) and math.isfinite(cursor)


def _check_expiry(expires_at: float | None) -> None:
    if expires_at is not None and (not _valid_cursor(expires_at) or expires_at <= time.time()):
        raise StorageError("The source cache deadline has already passed or is invalid.")


def _revision(variant: str, rows: Iterable[sqlite3.Row]) -> str:
    manifest = [(row["code"], row["fight_id"], row["digest"]) for row in rows]
    return hashlib.sha256(_encode([variant, manifest]).encode()).hexdigest()


def _report_context(report: Record) -> str:
    """Identify report-wide inputs used when extracting observations."""
    master = report.get("masterData")
    if master:
        # Names are display metadata. Changes to inferred caster rosters are
        # checked per fight and can be re-extracted from the same raw pages.
        master = {key: value for key, value in master.items() if key != "npcs"}
        if master.get("actors"):
            master["actors"] = [{key: value for key, value in actor.items() if key != "name"}
                                for actor in master["actors"]]
    return hashlib.sha256(_encode([report.get("startTime"), master]).encode()).hexdigest()


def _event_fight(fight: Record) -> Record:
    """Keep original page inputs separate from metadata used only to classify additional casters."""
    data = {k: v for k, v in fight.items() if k not in ("friendlyNPCs", "friendlyPets", "enemyPets", "enemyPlayers")}
    if data.get("enemyNPCs"):
        data["enemyNPCs"] = [{k: v for k, v in npc.items() if k != "petOwner"} for npc in data["enemyNPCs"]]
    return data


def _same_source(stored: str, supplied: str) -> bool:
    if stored == supplied:
        return True
    before, after = json.loads(stored), json.loads(supplied)
    if not isinstance(before.get("fight"), dict) or not isinstance(after.get("fight"), dict):
        return False
    return {**before, "fight": _event_fight(before["fight"])} == {**after, "fight": _event_fight(after["fight"])}


def _prepare_database(path: Path) -> None:
    # mkdir(parents=True) applies mode only to the final directory.
    missing = []
    for directory in path.parents:
        if directory.exists():
            break
        missing.append(directory)
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
    # The creation mode has no effect on an existing file. SQLite creates its
    # journal and shared-memory files with the database's permissions.
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(descriptor)


class Store:
    """Local storage for admissible observations and their source evidence."""

    def __init__(self, path: str | Path):
        self._in_memory = str(path) == ":memory:"
        if not self._in_memory:
            _prepare_database(Path(path))
        self._db = sqlite3.connect(path, isolation_level=None, timeout=15)
        self._db.row_factory = sqlite3.Row
        self._stages: dict[tuple[str, int], int] = {}
        self._contexts: dict[str, str] = {}
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA secure_delete = ON")
            self._db.execute("PRAGMA temp_store = MEMORY")
            with self._write():
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                app_id = self._db.execute("PRAGMA application_id").fetchone()[0]
                if (app_id, version) == (0, 0) and not self._db.execute(
                    "SELECT 1 FROM sqlite_master LIMIT 1"
                ).fetchone():
                    for statement in _SCHEMA:
                        self._db.execute(statement)
                    self._db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                    self._db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                elif app_id == _APPLICATION_ID and version in (1, 2):
                    if version == 1:
                        self._db.execute("ALTER TABLE observations ADD COLUMN expires_at REAL")
                    self._db.execute(_ENCOUNTER_SCHEMA)
                    self._db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                elif (app_id, version) != (_APPLICATION_ID, _SCHEMA_VERSION):
                    raise StorageError(
                        f"Unsupported local database schema {version}. "
                        "Open a compatible database or use a new data directory."
                    )
            self._db.execute("PRAGMA journal_mode = WAL")
            self.purge_expired(time.time())
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def analysis_snapshot(self) -> Iterator[None]:
        """Read one consistent view and publish its caches together."""
        if not self._db.in_transaction:
            self.purge_expired(time.time())
        with self._write():
            yield

    @contextmanager
    def _write(self) -> Iterator[None]:
        nested = self._db.in_transaction
        self._db.execute("SAVEPOINT nested_write" if nested else "BEGIN IMMEDIATE")
        try:
            yield
            self._db.execute("RELEASE nested_write" if nested else "COMMIT")
        except BaseException:
            if nested:
                self._db.execute("ROLLBACK TO nested_write")
                self._db.execute("RELEASE nested_write")
            else:
                self._db.rollback()
            raise

    def _remove_observation(self, code: str, fight_id: int) -> None:
        key = (code, fight_id)
        row = self._db.execute("SELECT variant FROM observations WHERE code=? AND fight_id=?", key).fetchone()
        if row:
            self._invalidate(row["variant"])
            self._db.execute("DELETE FROM observations WHERE code=? AND fight_id=?", key)

    def forget_report(self, code: str) -> None:
        with self._write():
            for _, fight_id in self.pulls(code):
                self._remove_observation(code, fight_id)
            self._db.execute("DELETE FROM downloads WHERE code=?", (code,))
            self._db.execute("DELETE FROM reports WHERE code=?", (code,))

    def encounter_knowledge(self, report: Record, fight: Record) -> Record | None:
        """Return historical encounter facts for these known settings, if any."""
        context = encounter_context(report, fight)
        if context is None:
            return None
        row = self._db.execute("SELECT payload FROM encounter_knowledge WHERE context=?",
                               (_encode(context),)).fetchone()
        return json.loads(row["payload"]) if row else None

    def _archive_encounters(self) -> ClearResult:
        """Fit each active cohort from eligible originals before removing its source identities."""
        observations = self._db.execute(
            "SELECT o.code, o.fight_id, o.variant, o.payload, o.observation_version, "
            "o.expires_at AS observation_expiry, d.expires_at AS page_expiry, d.generation "
            "FROM observations AS o LEFT JOIN downloads AS d "
            "ON d.code=o.code AND d.fight_id=o.fight_id AND d.state='complete' "
            "ORDER BY o.variant, o.code, o.fight_id"
        )
        restricted = unknown = outdated = 0
        for (_, code), rows in groupby(observations, key=lambda r: (r["variant"], r["code"])):
            source = self._db.execute("SELECT metadata, expires_at FROM reports WHERE code=?", (code,)).fetchone()
            if source is None:
                unknown += sum(1 for _ in rows)
                continue
            if source["expires_at"] is not None:
                restricted += sum(1 for _ in rows)
                continue
            report = json.loads(source["metadata"])
            fights = {fight["id"]: fight for fight in report.get("fights", [])}
            cohorts: dict[str, list[Record]] = {}
            for row in rows:
                fight = fights.get(row["fight_id"])
                if fight is None:
                    unknown += 1
                    continue
                if (row["observation_expiry"] is not None or row["page_expiry"] is not None
                        or fight.get("inProgress") is not False):
                    restricted += 1
                    continue
                context = encounter_context(report, fight)
                if context is None:
                    unknown += 1
                    continue
                # Formats 22–29 contain the same archive inputs as 30.
                # Original pages are optional when rebuilding encounter knowledge.
                if row["observation_version"] in (
                    "22", "23", "24", "25", "26", "27", "28", "29", engine.OBSERVATION_VERSION
                ):
                    observation = json.loads(row["payload"])
                elif row["generation"] is None:
                    outdated += 1
                    continue
                else:
                    observation = engine.observe(report, fight, self._events(row["generation"]))
                settings = (code, fight["id"], fight["encounterID"], fight["difficulty"], fight["hasEcho"],
                            fight["size"])
                observed = tuple(observation.get(field) for field in
                                 ("report_code", "fight_id", "encounter_id", "difficulty", "has_echo", "party_size"))
                if observed != settings:
                    raise StorageError("Saved observation disagrees with its report metadata. Clear was cancelled.")
                cohorts.setdefault(_encode(context), []).append(observation)
            for key, cohort in cohorts.items():
                incoming = summarise_cohort(cohort)
                if incoming:
                    old = self._db.execute("SELECT payload FROM encounter_knowledge WHERE context=?",
                                           (key,)).fetchone()
                    facts = merge_facts(json.loads(old["payload"]) if old else {}, incoming)
                    self._db.execute("INSERT INTO encounter_knowledge VALUES (?, ?) ON CONFLICT(context) "
                                     "DO UPDATE SET payload=excluded.payload", (key, _encode(facts)))
        count = self._db.execute("SELECT count(*) FROM encounter_knowledge").fetchone()[0]
        return ClearResult(count, restricted, unknown, outdated)

    def clear(self) -> ClearResult:
        """Keep encounter-level facts and remove every report and pull in one transaction."""
        with self._write():
            result = self._archive_encounters()
            self._db.execute("DELETE FROM downloads")
            self._db.execute("DELETE FROM analyses")
            self._db.execute("DELETE FROM knowledge")
            self._db.execute("DELETE FROM observations")
            self._db.execute("DELETE FROM reports")
        if not self._db.in_transaction:
            self._stages.clear()
            self._contexts.clear()
        return result

    def compact(self) -> None:
        """Return free database pages and WAL space to disk after a committed cleanup."""
        if self._in_memory:
            return
        if self._db.execute("PRAGMA freelist_count").fetchone()[0]:
            self._db.execute("VACUUM")
        busy, _, _ = self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            raise StorageError("SQLite is in use. Close other readers and run clear again to reclaim WAL space.")

    def purge_expired(self, now: float) -> None:
        """Evict expired raw pages and all derived data that used their evidence."""
        with self._write():
            reports = self._db.execute("SELECT code FROM reports WHERE expires_at<=?", (now,)).fetchall()
            for report in reports:
                self.forget_report(report["code"])
            expired = self._db.execute(
                "SELECT code, fight_id, state, generation FROM downloads "
                "WHERE expires_at<=? OR stage_deadline<=?", (now, now),
            ).fetchall()
            expired_observations = self._db.execute(
                "SELECT code, fight_id FROM observations WHERE expires_at<=?", (now,)
            ).fetchall()
            for row in expired:
                if row["state"] == "complete":
                    self._remove_observation(row["code"], row["fight_id"])
                self._db.execute("DELETE FROM downloads WHERE generation=?", (row["generation"],))
            for row in expired_observations:
                self._remove_observation(row["code"], row["fight_id"])
            for code in {row["code"] for row in (*expired, *expired_observations)}:
                self._db.execute(
                    "DELETE FROM reports WHERE code=? AND NOT EXISTS "
                    "(SELECT 1 FROM downloads WHERE code=?) AND NOT EXISTS "
                    "(SELECT 1 FROM observations WHERE code=?)", (code, code, code),
                )

    def reconcile_report(
        self, code: str, metadata: Record, *, expires_at: float | None = None,
        reobserve: Callable[[Record, Iterable[Record]], tuple[str, Record]] | None = None,
    ) -> None:
        """Retire evidence and interrupted downloads superseded by upstream changes."""
        if metadata.get("code", code) != code:
            raise StorageError("Report code does not match its metadata.")
        _check_expiry(expires_at)
        fights = {f["id"]: f for f in metadata.get("fights", [])}
        context = _report_context(metadata)
        self.purge_expired(time.time())
        with self._write():
            old = self.report(code)
            changed = False
            changed_fights: set[int] = set()
            old_fights: dict[int, Record] = {}
            if old is not None:
                for field in ("revision", "segments"):
                    previous, incoming = old.get(field), metadata.get(field)
                    if previous == incoming:
                        continue
                    if previous is not None and (incoming is None or incoming < previous):
                        raise StorageError(f"Discarded stale metadata for report {code}.")
                    # A new revision may start with fewer segments.
                    break
                changed = (_report_context(old) != context
                           or any(old.get(k) != metadata.get(k) for k in _GENERATION_FIELDS))
                old_fights = {f["id"]: f for f in old.get("fights", [])}
                changed_fights = {fid for fid, f in old_fights.items()
                                  if fid not in fights or _event_fight(f) != _event_fight(fights[fid])}
            existing = [r["fight_id"] for r in self._db.execute(
                "SELECT fight_id FROM downloads WHERE code=? UNION "
                "SELECT fight_id FROM observations WHERE code=?", (code, code)
            )]
            obsolete = {fid for fid in existing if changed or fid in changed_fights
                        or ("fights" in metadata and fid not in fights)}
            if old is not None and old != metadata and not changed:
                for fid in set(existing) - obsolete:
                    if fid not in old_fights or fid not in fights:
                        continue
                    if peer_cast_sources(old, old_fights[fid]) == peer_cast_sources(metadata, fights[fid]):
                        continue
                    # The subject's raw events are still valid. Reproject a retained
                    # pull atomically when another fight changes its caster evidence.
                    complete = self._db.execute("SELECT generation FROM downloads WHERE code=? AND fight_id=? "
                                                "AND state='complete'", (code, fid)).fetchone()
                    if complete is not None and reobserve is not None:
                        variant, obs = reobserve(fights[fid], self._events(complete["generation"]))
                        self._put_observation(code, fid, variant, obs)
                    else:
                        obsolete.add(fid)
            for fight_id in obsolete:
                key = (code, fight_id)
                self._remove_observation(*key)
                self._db.execute("DELETE FROM downloads WHERE code=? AND fight_id=?", key)
            self._db.execute(
                "INSERT INTO reports VALUES (?, ?, ?) ON CONFLICT(code) DO UPDATE "
                "SET metadata=excluded.metadata, expires_at=excluded.expires_at",
                (code, _encode(metadata), expires_at),
            )
        self._contexts[code] = context

    def report(self, code: str) -> Record | None:
        row = self._db.execute(
            "SELECT metadata FROM reports WHERE code = ?", (code,)
        ).fetchone()
        return json.loads(row["metadata"]) if row else None

    def begin_pull(
        self, code: str, fight_id: int, source: Record, start: Cursor,
        *, refresh: bool = False, expires_at: float | None = None,
    ) -> bool:
        """Resume a matching stage or begin a new one. False means already complete."""
        if not _valid_cursor(start):
            raise StorageError("The starting event cursor must be a finite number.")
        _check_expiry(expires_at)
        key = (code, fight_id)
        payload = _encode(source)
        self.purge_expired(time.time())
        with self._write():
            if not self._source_is_current(code, fight_id, source):
                raise StorageError(f"Report {code} changed. Fetch its metadata again.")
            rows = self._db.execute(
                "SELECT * FROM downloads WHERE code=? AND fight_id=?", key
            )
            existing = {row["state"]: row for row in rows}
            staged = existing.get("staged")
            if staged:
                if _same_source(staged["source"], payload) and staged["first_cursor"] == start:
                    self._stages[key] = staged["generation"]
                    self._restrict(staged["generation"], expires_at)
                    return True
                self._db.execute(
                    "DELETE FROM downloads WHERE generation=?", (staged["generation"],)
                )
            complete = existing.get("complete")
            if (not refresh and complete and _same_source(complete["source"], payload)
                    and complete["first_cursor"] == start):
                self._restrict(complete["generation"], expires_at)
                self._stages.pop(key, None)
                return False
            row = self._db.execute(
                "INSERT INTO downloads(code, fight_id, state, source, first_cursor, "
                "next_cursor, expires_at, stage_deadline) VALUES (?, ?, 'staged', ?, ?, ?, ?, ?) "
                "RETURNING generation",
                (*key, payload, start, start, expires_at, time.time() + _STAGE_IDLE_SECONDS),
            ).fetchone()
            self._stages[key] = row["generation"]
            return True

    def _source_is_current(self, code: str, fight_id: int, source: Record) -> bool:
        incoming = source.get("report", {})
        report = self.report(code)
        if report is None:
            return not incoming
        if any(incoming[k] != report.get(k) for k in _GENERATION_FIELDS if k in incoming):
            return False
        if incoming and code in self._contexts and self._contexts[code] != _report_context(report):
            return False
        if "fights" not in report:
            return True
        fight = next((f for f in report["fights"] if f["id"] == fight_id), None)
        return fight is not None and ("fight" not in source or _event_fight(source["fight"]) == _event_fight(fight))

    def _stage(self, code: str, fight_id: int) -> sqlite3.Row:
        generation = self._stages.get((code, fight_id))
        row = self._db.execute(
            "SELECT generation, next_cursor FROM downloads AS d "
            "WHERE generation=:generation AND state='staged' AND stage_deadline>:now "
            "AND (expires_at IS NULL OR expires_at>:now) AND NOT EXISTS "
            "(SELECT 1 FROM reports r WHERE r.code=d.code AND r.expires_at<=:now)",
            {"generation": generation, "now": time.time()},
        ).fetchone()
        if row is None:
            raise StorageError(f"Download for {code}/{fight_id} changed. Begin the pull again.")
        return row

    def pending_cursor(self, code: str, fight_id: int) -> Cursor | None:
        return self._stage(code, fight_id)["next_cursor"]

    def _restrict(self, generation: int, expires_at: float | None) -> None:
        if expires_at is not None:
            self._db.execute(
                "UPDATE downloads SET expires_at=? WHERE generation=? "
                "AND (expires_at IS NULL OR expires_at>?)", (expires_at, generation, expires_at),
            )

    def restrict_expiry(self, code: str, fight_id: int, expires_at: float) -> None:
        _check_expiry(expires_at)
        with self._write():
            self._restrict(self._stage(code, fight_id)["generation"], expires_at)

    def stage_page(
        self, code: str, fight_id: int, cursor: Cursor, events: list[Record],
        next_cursor: Cursor | None,
    ) -> None:
        if not _valid_cursor(cursor) or (next_cursor is not None and (
            not _valid_cursor(next_cursor) or next_cursor <= cursor
        )):
            raise StorageError("Event pagination requires finite, strictly advancing cursors.")
        if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
            raise StorageError("An event page must be a list of event objects.")
        with self._write():
            row = self._stage(code, fight_id)
            if cursor != row["next_cursor"]:
                raise StorageError(f"Unexpected event cursor for {code}/{fight_id}. Resume the pull.")
            self._db.execute(
                "INSERT INTO pages VALUES (?, ?, ?)", (row["generation"], cursor, _encode(events)),
            )
            self._db.execute(
                "UPDATE downloads SET next_cursor=?, stage_deadline=? WHERE generation=?",
                (next_cursor, time.time() + _STAGE_IDLE_SECONDS, row["generation"]),
            )

    def _events(self, generation: int) -> Iterator[Record]:
        rows = self._db.execute(
            "SELECT events FROM pages WHERE generation=? ORDER BY cursor", (generation,)
        )
        # Even a pull with no events has a terminal page. Opening the cursor here
        # pins its SQLite snapshot while the caller consumes the stream.
        first = rows.fetchone()
        if first is None:
            raise StorageError("Raw event pages are unavailable. Reopen the pull.")
        return (event for row in chain((first,), rows) for event in json.loads(row["events"]))

    def staged_events(self, code: str, fight_id: int) -> Iterator[Record]:
        row = self._stage(code, fight_id)
        if row["next_cursor"] is not None:
            raise StorageError(f"Download for {code}/{fight_id} still has pages to fetch.")
        return self._events(row["generation"])

    def finish_pull(
        self, code: str, fight_id: int, variant: str, observation: Record,
    ) -> None:
        with self._write():
            row = self._stage(code, fight_id)
            if row["next_cursor"] is not None:
                raise StorageError(f"Cannot publish an incomplete download for {code}/{fight_id}.")
            self._db.execute(
                "DELETE FROM downloads WHERE code=? AND fight_id=? AND state='complete'",
                (code, fight_id),
            )
            self._db.execute(
                "UPDATE downloads SET state='complete', stage_deadline=NULL WHERE generation=?",
                (row["generation"],),
            )
            self._put_observation(code, fight_id, variant, observation)
            # The new complete download now owns the deadline, even when its
            # observation is identical to one kept through an earlier clear.
            self._db.execute("UPDATE observations SET expires_at=NULL "
                             "WHERE code=? AND fight_id=? AND expires_at IS NOT NULL", (code, fight_id))
        self._stages.pop((code, fight_id))

    def _put_observation(
        self, code: str, fight_id: int, variant: str, observation: Record,
    ) -> None:
        if observation.get("report_code") != code or observation.get("fight_id") != fight_id:
            raise StorageError(f"Observation identity does not match pull {code}/{fight_id}.")
        if not variant:
            raise StorageError("An observation requires a variant key.")
        payload = _encode(observation)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        old = self._db.execute(
            "SELECT variant, digest FROM observations WHERE code=? AND fight_id=?", (code, fight_id)
        ).fetchone()
        if old and old["variant"] == variant and old["digest"] == digest:
            return
        affected = {variant}
        if old:
            affected.add(old["variant"])
        for key in affected:
            self._invalidate(key)
        self._db.execute(
            "INSERT INTO observations(code, fight_id, variant, payload, digest) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(code, fight_id) "
            "DO UPDATE SET variant=excluded.variant, payload=excluded.payload, digest=excluded.digest",
            (code, fight_id, variant, payload, digest),
        )

    def record_transient_pull(
        self, code: str, fight_id: int, variant: str, observation: Record
    ) -> None:
        if not self._in_memory:
            raise StorageError("Transient pulls require an in-memory store.")
        with self._write():
            self._put_observation(code, fight_id, variant, observation)

    def _invalidate(self, variant: str) -> None:
        self._db.execute("DELETE FROM knowledge WHERE variant=?", (variant,))
        self._db.execute(
            "DELETE FROM analyses WHERE (code, fight_id) IN "
            "(SELECT code, fight_id FROM observations WHERE variant=?)", (variant,),
        )

    def pulls(self, code: str | None = None) -> list[tuple[str, int]]:
        query = "SELECT code, fight_id FROM observations"
        args = () if code is None else (code,)
        if code is not None:
            query += " WHERE code=?"
        rows = self._db.execute(query + " ORDER BY code, fight_id", args)
        return [(row["code"], row["fight_id"]) for row in rows]

    def _complete(self, code: str, fight_id: int) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT generation, source FROM downloads "
            "WHERE code=? AND fight_id=? AND state='complete'", (code, fight_id),
        ).fetchone()
        if row is None:
            if self._db.execute("SELECT 1 FROM observations WHERE code=? AND fight_id=?",
                                (code, fight_id)).fetchone():
                raise DownloadsCleared(f"Raw event pages are unavailable for {code}/{fight_id}. "
                                       f"Run 'raid-analysis analyse {code}' online to download them again.")
            raise StorageError(f"No complete download for {code}/{fight_id}.")
        return row

    def source(self, code: str, fight_id: int) -> Record:
        return json.loads(self._complete(code, fight_id)["source"])

    def raw_events(self, code: str, fight_id: int) -> Iterator[Record]:
        return self._events(self._complete(code, fight_id)["generation"])

    def rebuildable_pulls(self) -> list[tuple[str, int]]:
        """List published observations for which the source event pages are retained."""
        rows = self._db.execute("SELECT o.code, o.fight_id FROM observations AS o JOIN downloads AS d "
                                "USING (code, fight_id) WHERE d.state='complete' ORDER BY o.code, o.fight_id")
        return [(row["code"], row["fight_id"]) for row in rows]

    def replace_observations(
        self, observations: Iterable[tuple[str, int, str, Record]], *,
        targets: Iterable[tuple[str, int]] | None = None,
    ) -> None:
        """Rebuild the specified published pulls atomically, defaulting to all of them."""
        with self._write():
            remaining = set(self.pulls())
            if targets is not None:
                selected = set(targets)
                if not selected <= remaining:
                    raise StorageError("A pull selected for rebuild is no longer available.")
                remaining = selected
            for code, fight_id, variant, observation in observations:
                key = (code, fight_id)
                if key not in remaining:
                    raise StorageError(f"Unexpected or repeated pull in rebuild: {code}/{fight_id}.")
                self._put_observation(code, fight_id, variant, observation)
                remaining.remove(key)
            if remaining:
                raise StorageError("Rebuild omitted published pulls. Changes were rolled back.")

    def _stored(self, code: str, fight_id: int) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT variant, payload FROM observations WHERE code=? AND fight_id=?", (code, fight_id)
        ).fetchone()
        if row is None:
            raise StorageError(f"No published observation for {code}/{fight_id}.")
        return row

    def observation(self, code: str, fight_id: int) -> Record:
        return json.loads(self._stored(code, fight_id)["payload"])

    def stale_pulls(self, observation_version: str, *, code: str | None = None) -> list[tuple[str, int]]:
        query = "SELECT code, fight_id FROM observations WHERE observation_version IS NOT ?"
        args = [observation_version]
        if code is not None:
            query += " AND code=?"
            args.append(code)
        rows = self._db.execute(query + " ORDER BY code, fight_id", args)
        return [(row["code"], row["fight_id"]) for row in rows]

    def needs_rebuild(self, observation_version: str) -> bool:
        row = self._db.execute(
            "SELECT EXISTS (SELECT 1 FROM observations WHERE observation_version IS NOT ?)",
            (observation_version,),
        ).fetchone()
        return bool(row[0])

    def variant(self, code: str, fight_id: int) -> str:
        return self._stored(code, fight_id)["variant"]

    def revision(self, variant: str) -> str:
        rows = self._db.execute(
            "SELECT code, fight_id, digest FROM observations WHERE variant=? ORDER BY code, fight_id",
            (variant,),
        )
        return _revision(variant, rows)

    def learning_input(self, variant: str) -> tuple[str, list[Evidence]]:
        rows = self._db.execute(
            "SELECT code, fight_id, digest, payload FROM observations "
            "WHERE variant=? ORDER BY code, fight_id", (variant,),
        ).fetchall()
        evidence = [(r["code"], r["fight_id"], json.loads(r["payload"])) for r in rows]
        return _revision(variant, rows), evidence

    def _check_revision(self, variant: str, revision: str) -> None:
        if self.revision(variant) != revision:
            raise StorageError("Evidence changed during analysis. Run the analysis again.")

    def cached_knowledge(self, variant: str, engine_version: str, revision: str) -> Record | None:
        row = self._db.execute(
            "SELECT payload FROM knowledge WHERE variant=? AND engine=? AND revision=?",
            (variant, engine_version, revision),
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def save_knowledge(
        self, variant: str, engine_version: str, revision: str, result: Record
    ) -> None:
        with self._write():
            self._check_revision(variant, revision)
            self._db.execute(
                "INSERT INTO knowledge VALUES (?, ?, ?, ?) ON CONFLICT(variant) DO UPDATE SET "
                "engine=excluded.engine, revision=excluded.revision, payload=excluded.payload",
                (variant, engine_version, revision, _encode(result)),
            )

    def cached_analysis(
        self, code: str, fight_id: int, engine_version: str, revision: str
    ) -> Record | None:
        row = self._db.execute(
            "SELECT payload FROM analyses WHERE code=? AND fight_id=? AND engine=? AND revision=?",
            (code, fight_id, engine_version, revision),
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def save_analysis(
        self, code: str, fight_id: int, engine_version: str, revision: str, result: Record
    ) -> None:
        with self._write():
            self._check_revision(self.variant(code, fight_id), revision)
            self._db.execute(
                "INSERT INTO analyses VALUES (?, ?, ?, ?, ?) ON CONFLICT(code, fight_id) "
                "DO UPDATE SET engine=excluded.engine, revision=excluded.revision, "
                "payload=excluded.payload", (code, fight_id, engine_version, revision, _encode(result)),
            )
