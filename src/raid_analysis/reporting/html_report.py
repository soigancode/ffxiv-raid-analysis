"""Render an analysis snapshot as a self-contained, offline HTML document."""

from base64 import b64encode
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from importlib.resources import files

from ..service import Record, ReportReview
from .avoidable_report import avoidable_diagram
from .brief import BriefEvent, pull_brief
from .encounter_history import history_lines
from .exports import REPORT_PROLOGUE
from .map_geometry import frame_events, mechanic_steps
from .report_icon import raid_icon_uri
from .spatial_report import diagram_styles, mechanic_diagram
from .time_format import elapsed_clock as _clock
from .tower_report import tower_diagram


_OUTCOMES = {"wipe": "Wipe", "clear": "Clear", "incomplete": "Incomplete", "unknown": "Unknown"}


def _report_time(milliseconds: int | None) -> str:
    if milliseconds is None:
        return "Start time unavailable"
    try:
        seconds, fraction = divmod(milliseconds, 1000)
        utc = datetime.fromtimestamp(seconds, UTC).replace(microsecond=fraction * 1000)
        local = utc.astimezone()
    except (OverflowError, OSError, ValueError):
        return "Start time unavailable"
    offset = local.isoformat()[-6:]
    zone = "UTC" if offset == "+00:00" else f"UTC{offset}"
    return (f'Started <time datetime="{utc.isoformat(timespec="milliseconds")}">'
            f'{local:%d %b %Y, %H:%M} {zone}</time>')


def _pull_diagrams(result: Record, brief: list[BriefEvent]) -> tuple[str, dict[BriefEvent, tuple[int, int]]]:
    """List maps by their displayed timestamps and link each callout to its original frame."""
    matches: dict[BriefEvent, dict[int, int]] = {}
    radial = result.get("radial_findings", [])
    towers = result.get("tower_maps", [])
    area_start = len(radial) + len(towers)
    findings = [*radial, *towers, *result.get("avoidable_maps", [])]
    callouts = frozenset((e.time_ms, e.source_event) for e in brief if e.source_event is not None)
    available = []
    for index, finding in enumerate(findings):
        steps = (mechanic_steps(finding, callouts) if index < len(radial)
                 else dict(enumerate(finding["map_frames"])))
        if steps:
            available.append(index)
        for step, frame in steps.items():
            sources = {(frame["time_ms"], source) for source in frame_events(frame)}
            if index >= area_start:
                # The callout can give the time HP dropped while the map shows
                # the earlier cast snapshot. Only its linked packet can navigate here.
                sources.update((h.get("time_ms"), h["event"]) for c in frame["casts"] for h in c["hits"])
            for event in brief:
                if (event.time_ms, event.source_event) in sources:
                    matches.setdefault(event, {})[index] = step
    if not available:
        return "", {}
    featured = None
    targets = {}
    for event in brief:
        if candidates := matches.get(event):
            # Every cast on a tower map belongs to that sequence. Radial maps
            # also include nearby casts, so prefer an event's own map.
            index = min(candidates, key=lambda i: (
                i < len(radial) and findings[i].get("anchor", {}).get("event") != event.source_event,
                i != featured, i))
            targets[event] = (index, candidates[index])
            if featured is None:
                featured = index
    has_wipe_finding = result.get("outcome") == "wipe" and (
        brief or result.get("wipe_sequence") or result.get("root_cause")
        or result.get("terminal_event") or result.get("wipe_called"))
    if result.get("outcome") == "clear":
        featured = None
    elif featured is None and not has_wipe_finding:
        featured = available[0]
    diagrams = []
    if featured is None and has_wipe_finding:
        diagrams.append("<h3>Other mapped mechanics</h3>")
    # Keep the original indices in map IDs so links still identify the same occurrence.
    for index in sorted(available, key=lambda i: findings[i]["anchor"]["time_ms"], reverse=True):
        focus_event = next((event.source_event for event, (i, _) in targets.items() if i == index), None)
        if index < len(radial):
            diagram = mechanic_diagram(findings[index], result, index, focus_event=focus_event,
                                      callouts=callouts, initially_open=index == featured)
        elif index < area_start:
            diagram = tower_diagram(findings[index], result, index, focus_event=focus_event,
                                    initially_open=index == featured)
        else:
            step = next((s for i, s in targets.values() if i == index), None)
            diagram = avoidable_diagram(findings[index], result, index, focus_step=step,
                                        initially_open=index == featured)
        diagrams.append(diagram)
    return "".join(diagrams), targets


def _brief_row(result: Record, event: BriefEvent, target: tuple[int, int] | None) -> str:
    clock = f'<span class="clock">{_clock(event.time_ms, precise=True)}</span>'
    description = escape(event.text)
    if target is None:
        return f'<li>{clock} <span>{description}</span></li>'

    diagram, step = target
    group = f'map-{int(result["pull"])}-{diagram}'
    return (f'<li><button type="button" class="brief-map-jump" data-time-control="{group}-time-{step}" '
            f'aria-controls="{group}-frame-{step}">{clock} <span>{description}</span></button></li>')


def _pull(result: Record) -> str:
    pull = int(result["pull"])
    outcome = result["outcome"]
    label = _OUTCOMES[outcome]
    headline, lines = pull_brief(result)
    finding = f'<span class="finding">{escape(headline)}</span>' if headline else ""
    duration = result.get("duration_ms")
    duration_label = _clock(duration) if duration is not None else "—"
    deaths = result["deaths"]
    deaths_label = str(int(deaths)) if deaths is not None else "Unknown"
    diagrams, targets = _pull_diagrams(result, lines)
    newest_first = sorted(lines, key=lambda event: event.time_ms, reverse=True)
    points = "".join(_brief_row(result, event, targets.get(event)) for event in newest_first)
    brief = f'<ul class="pull-brief" role="list">{points}</ul>' if points else ""
    contents = brief + diagrams
    if history := result.get("encounter_history"):
        items = "".join(f"<li>{escape(line)}</li>" for line in history_lines(history))
        contents += (f'<details class="encounter-history"><summary>Encounter knowledge</summary>'
                     f'<ul>{items}</ul></details>')
    chevron = '<span class="chevron" aria-hidden="true"></span>' if contents else ""
    cells = f"""<span class="pull-number">{chevron}Pull {pull}</span>
<span class="encounter"><span class="sr-only">Encounter </span>{escape(result['encounter'])}</span>
<span class="result"><span class="badge {outcome}">{label}</span> {finding}</span>
<span class="numeric"><span class="mobile-label">Deaths </span>{deaths_label}</span>
<span class="numeric"><span class="mobile-label">Duration </span>{duration_label}</span>"""
    if not contents:
        return f'<article class="pull" id="pull-{pull}"><div class="pull-grid">{cells}</div></article>'
    return (f'<details class="pull" id="pull-{pull}"><summary class="pull-grid">{cells}</summary>'
            f'<div class="pull-body">{contents}</div></details>')


def _statistics(review: ReportReview) -> str:
    results = review.results
    counts = Counter(row["outcome"] for row in results)
    deaths = [row["deaths"] for row in results if row["deaths"] is not None]
    fields = [
        ("Pulls", str(len(results)), f"of {review.total_pulls} in report" if len(results) != review.total_pulls else ""),
        ("Clears", str(counts["clear"]), ""),
        ("Wipes", str(counts["wipe"]), ""),
        ("Deaths", str(sum(deaths)) if deaths else "—",
         f"across {len(deaths)} counted pulls" if len(deaths) != len(results) else ""),
    ]
    cells = []
    for name, value, note in fields:
        extra = f" <small>{note}</small>" if note else ""
        cells.append(f'<div><dt>{name}</dt><dd>{value}{extra}</dd></div>')
    notes = []
    for outcome in ("incomplete", "unknown"):
        if counts[outcome]:
            description = "still in progress" if outcome == "incomplete" else "with unknown outcome"
            notes.append(f'{counts[outcome]} {description}')
    context = f'<p class="scope">{" · ".join(notes)}</p>' if notes else ""
    return f'<dl class="stats">{"".join(cells)}</dl>{context}'


def _pull_section(title: str, section_id: str, rows: str, *, folded: bool = False) -> str:
    if rows:
        content = f"""<div class="columns pull-grid" aria-hidden="true"><span>Pull</span>
<span>Encounter</span><span>Outcome and findings</span><span>Deaths</span><span>Duration</span></div>{rows}"""
    else:
        content = '<p class="empty">No encounter pulls are available in this selection.</p>'
    if folded:
        return (f'<details class="pull-index"><summary><h2>{title}</h2></summary>'
                f'<div id="{section_id}">{content}</div></details>')
    return (f'<section id="{section_id}" aria-labelledby="{section_id}-title">'
            f'<h2 id="{section_id}-title">{title}</h2>{content}</section>')


def _revisions(results: list[Record]) -> str:
    if not results:
        return ""
    engines: dict[str, dict[str, list[int]]] = {}
    for result in results:
        engine = str(result.get("engine_version") or "unknown")
        revision = str(result.get("knowledge_revision") or "unknown")
        engines.setdefault(engine, {}).setdefault(revision, []).append(result["pull"])
    revisions = {rev for group in engines.values() for rev in group}
    if len(engines) == 1:
        label = f"Engine {escape(next(iter(engines)))}"
        if len(revisions) == 1:
            return f'<div>{label} · Knowledge revision <code>{escape(next(iter(revisions)))}</code></div>'
    else:
        label = f"{len(engines)} engine versions"
    count = len(revisions)
    noun = "revision" if count == 1 else "revisions"
    groups = []
    for engine, group in engines.items():
        rows = []
        for revision, pulls in group.items():
            scope = "Pull" if len(pulls) == 1 else "Pulls"
            numbers = ", ".join(str(int(pull)) for pull in pulls)
            rows.append(f'<li>{scope} {numbers} · <code>{escape(revision)}</code></li>')
        heading = f'<div>Engine {escape(engine)}</div>' if len(engines) > 1 else ""
        groups.append(f'{heading}<ul>{"".join(rows)}</ul>')
    return (f'<details class="revision-list"><summary>{label} · {count} knowledge {noun}</summary>'
            f'{"".join(groups)}</details>')


def render_report(code: str, review: ReportReview, *, selected_pull: int | None = None,
                  offline: bool = False) -> str:
    """Render the provided results, leading with the requested pull when supplied."""
    encounters = {row["encounter"] for row in review.results}
    heading = escape(next(iter(encounters))) if len(encounters) == 1 else "Encounter report"
    code_text = escape(code)
    styles = files("raid_analysis.reporting").joinpath("report.css").read_text(encoding="utf-8")
    snapshot = '<span class="snapshot">Offline snapshot</span>' if offline else ""
    rows = []
    focused = ""
    for row in review.results:
        rendered = _pull(row)
        if row["pull"] == selected_pull:
            focused = rendered
        else:
            rows.append(rendered)
    jump = ""
    if selected_pull is not None:
        if not focused:
            raise ValueError(f"Pull {selected_pull} is unavailable in the selected evidence.")
        pull_list = _pull_section("Selected pull", "pulls", focused)
        if rows:
            jump = '<a class="jump" href="#other-pulls">Browse other pulls ↓</a>'
            pull_list += _pull_section(f"Other pulls ({len(rows)})", "other-pulls", "".join(rows), folded=True)
    else:
        pull_list = _pull_section("Pulls", "pulls", "".join(rows))

    unavailable = ""
    if review.unavailable:
        ids = ", ".join(str(int(pull)) for pull in review.unavailable)
        unavailable = f'<p class="notice">Evidence is unavailable for pulls {ids}.</p>'
    script = files("raid_analysis.reporting").joinpath("report.js").read_text(encoding="utf-8")
    script_hash = b64encode(sha256(script.encode("utf-8")).digest()).decode("ascii")
    return f"""{REPORT_PROLOGUE}<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{script_hash}'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'">
<title>{heading} · {code_text} · FFXIV Raid Analysis</title><style>{styles}\n{diagram_styles(review.results)}</style></head>
<body><a class="skip" href="#pulls">Skip to pulls</a>
<header><div class="wrap masthead"><span class="brand"><img src="{raid_icon_uri()}" width="25" height="25" alt="">FFXIV Raid Analysis</span>{snapshot}</div></header>
<main class="wrap"><div class="heading"><div><h1>{heading}</h1>
<p class="source"><span>FF Logs report <code>{code_text}</code></span> <span>{_report_time(review.report_start_ms)}</span></p></div>{jump}</div>
{_statistics(review)}{unavailable}{pull_list}</main>
<footer class="wrap">{_revisions(review.results)}<div>FINAL FANTASY XIV © SQUARE ENIX</div></footer><script>{script}</script></body></html>"""
