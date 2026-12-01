"""Present the HP measured at a selected map event and its linked damage."""

from collections import defaultdict
from html import escape

from ..service import Record, player_label
from .time_format import elapsed_clock


def _percent(sample: Record | None) -> str:
    if sample is None:
        return "—"
    hp, maximum = sample["hp"], sample["max_hp"]
    percent = f"{100 * hp / maximum:.1f}".removesuffix(".0")
    if percent == "0" and hp > 0:
        return "<0.1%"
    if percent == "100" and hp < maximum:
        return ">99.9%"
    return percent + "%"


def _fraction(sample: Record) -> str:
    return f"{sample['hp']:,}/{sample['max_hp']:,} HP"


def _observation(sample: Record) -> str:
    time = elapsed_clock(sample["time_ms"], precise=True)
    detail = f"at {time} · {_fraction(sample)} · event {sample['event']}"
    if "unavailable_ms" in sample:
        when = elapsed_clock(sample["unavailable_ms"], precise=True)
        events = ", ".join(map(str, sample["unavailable_events"]))
        noun = "event" if len(sample["unavailable_events"]) == 1 else "events"
        reason = "HP readings disagree" if sample.get("conflicting_hp") else "HP unavailable"
        detail += f" · {reason} at {when} ({noun} {events})"
    return detail


def health_cell(sample: Record | None, death: Record | None, at: int) -> str:
    if death is not None:
        detail = f"Dead · death recorded at {elapsed_clock(death['time_ms'], precise=True)} · event {death['event']}"
        return f'<td class="map-hp" title="{detail}">0%</td>'
    if sample is None:
        return '<td class="map-hp" title="No usable HP reading for this life">—</td>'
    when = "Recorded" if sample["time_ms"] == at else "Last observed"
    detail = f"{when} {_observation(sample)}"
    if sample["hp"] == 0:
        detail = f"Dead · {detail}"
    return f'<td class="map-hp" title="{detail}">{escape(_percent(sample))}</td>'


def _supported_removals(findings: list[Record], overlaps: list[Record]) -> dict[int, int]:
    """Accept an exact overlap witness or recurring chain with this subject's original events."""
    overlap_pairs: set[tuple[int, int, int]] = set()
    for overlap in overlaps:
        for side, removal in zip(("first", "second"), overlap.get("carrier_removals", [])):
            cast = overlap.get(side + "_cast_event")
            if cast is not None and overlap.get(side + "_carrier") == removal["player"]:
                overlap_pairs.add((cast, removal["event"], removal["player"]))

    candidates: dict[int, set[int]] = defaultdict(set)
    for finding in findings:
        for carrier in finding.get("carriers", []):
            removal, packet = carrier.get("removal_event"), carrier.get("followup")
            if removal is None or not packet:
                continue
            cast, player = packet["event"], carrier["player"]
            if (cast, removal, player) in overlap_pairs:
                candidates[cast].add(removal)
                continue
            for chain in finding.get("consequences", []):
                if (packet.get("source"), packet.get("ability")) != (chain["source"], chain["attack_id"]):
                    continue
                # Carrier references belong only to the current pull. Intersect the full
                # references before examining event numbers that can repeat in peer pulls.
                shared = set(carrier.get("evidence", [])).intersection(chain["evidence"])
                witnessed = {ref.rsplit("/event ", 1)[-1] for ref in shared}
                if {str(removal), str(cast)} <= witnessed and any(
                        e["player"] == player and e["ability"] == chain["effect_id"] and str(e["event"]) in witnessed
                        for e in packet.get("effects", [])):
                    candidates[cast].add(removal)
    return {cast: next(iter(removals)) for cast, removals in candidates.items() if len(removals) == 1}


def delayed_consequences(finding: Record, result: Record) -> dict[int, list[Record]]:
    """Attach each consequential applied hit to its supported original removal or initiating cast."""
    frames, overlaps = finding["map_frames"], result.get("overlaps", [])
    findings = result.get("radial_findings") or [finding]
    supported = _supported_removals(findings, overlaps)
    removal_hits = {h["hit_event"]: h["removal_event"] for f in findings for frame in f.get("map_frames", [])
                    for h in frame.get("health_outcomes", []) if h.get("removal_event") in frame["removals"]
                    and h["removal_event"] == supported.get(h["cast_event"]) and h["hit_ms"] > frame["time_ms"]}
    closing = {(f["second_cast_event"], player) for f in overlaps if f.get("closing") and "second_cast_event" in f
               for player in f["players"]}
    recipient_hits: dict[tuple[int, int], set[int]] = defaultdict(set)
    amounts: dict[int, set[int]] = defaultdict(set)
    packets = [c for frame in frames for c in frame["casts"]]
    packets.extend(c["followup"] for c in finding.get("carriers", []) if c.get("followup"))
    for packet in packets:
        for hit in packet.get("hits", []):
            recipient_hits[packet["event"], hit["player"]].add(hit["event"])
            if hit.get("amount") is not None:
                amounts[hit["event"]].add(hit["amount"])

    by_origin: dict[int, list[Record]] = defaultdict(list)
    for frame in frames:
        cast_events = {c["event"] for c in frame["casts"]}
        for hit in frame.get("health_outcomes", []):
            if hit["hit_ms"] <= frame["time_ms"]:
                continue
            cast, event = hit["cast_event"], hit["hit_event"]
            origin = removal_hits.get(event, cast)
            if origin == cast and cast not in cast_events:
                continue
            if origin != cast and (origin != hit.get("removal_event") or origin not in frame["removals"]):
                continue
            before, after = hit["pre_hit"], hit["after"]
            measured_loss = (before is not None and before["hp"] > 0 and after is not None and after["hp"] == 0
                             and not hit.get("after_conflict_events") and len(amounts[event]) == 1
                             and next(iter(amounts[event])) > 0)
            recipient = cast, hit["player"]
            closing_hit = recipient in closing and recipient_hits[recipient] == {event}
            if hit.get("death_event") is not None or measured_loss or closing_hit:
                by_origin[origin].append(hit)
    return by_origin


def roster_outcomes(frames: list[Record], losses: dict[int, list[Record]]) -> dict[int, list[Record]]:
    """Keep losses at their established origin and show survived avoidable hits at their cast."""
    by_origin = {origin: list(hits) for origin, hits in losses.items()}
    shown = {h["hit_event"] for hits in losses.values() for h in hits}
    for frame in frames:
        avoidable = {(cast["event"], hit["event"], hit["player"]) for cast in frame["casts"]
                     for hit in cast.get("hits", []) if hit.get("avoidable_evidence")}
        for outcome in frame.get("health_outcomes", []):
            cast, event = outcome["cast_event"], outcome["hit_event"]
            if (cast, event, outcome["player"]) in avoidable and event not in shown:
                by_origin.setdefault(cast, []).append(outcome)
                shown.add(event)
    return by_origin


def consequence_health(hit: Record) -> tuple[str, str, str]:
    before = hit["pre_hit"] or hit.get("pre_hit_last_known")
    after = hit["after"] or before
    change = f"{_percent(before)} → {_percent(after)}" if before or after else "—"
    notes = []
    pre_hint = f"Last known before the hit {_observation(before)}" if before else "HP before the hit unavailable"
    post_hint = "HP on the damage packet unavailable"
    if hit["after"]:
        post_hint = f"Recorded on the damage packet {_observation(hit['after'])}"
    elif after:
        notes.append("last known")
    if hit.get("after_conflict_events"):
        notes.append("conflicting readings")
    return change, " · ".join(notes), f"{pre_hint}. {post_hint}."


def consequence_row(hit: Record, origin: int, at: int, heading: str, columns: int, qualifier: str = "") -> str:
    """Align the final percentage with the recipient's selected HP."""
    change, note, hint = consequence_health(hit)
    delay = f'+{(hit["hit_ms"] - at) / 1000:.3f}s'
    ability = f'{hit["name"]} ({qualifier})' if qualifier else hit["name"]
    return (f'<tr class="map-consequence" data-for-player="{int(hit["player"])}" '
            f'data-origin-event="{int(origin)}" data-hit-event="{int(hit["hit_event"])}">'
            f'<td class="map-hit-label" headers="{heading}"><span class="clock">{delay}</span> {escape(ability)}</td> '
            f'<td class="map-hp" headers="{heading}" title="{escape(hint)}">{escape(change)}</td> '
            f'<td class="map-hit-note" colspan="{columns - 2}" headers="{heading}">'
            f'{escape(note)}</td></tr>')


def impact_sources(hit: Record, names: dict[int, str]) -> list[tuple[int, int, str]]:
    name = player_label(hit["player"], names)
    label = f'{hit["name"]} on {name}'
    sources = [(hit["hit_ms"], hit["hit_event"], f'{label} · applied damage from cast event {hit["cast_event"]}')]
    for key, when in (("pre_hit", "Last reading before damage"), ("after", "On damage")):
        if sample := hit[key]:
            detail = f"{label} · {when} · {_percent(sample)} · {_fraction(sample)}"
            sources.append((sample["time_ms"], sample["event"], detail))
        elif key == "pre_hit" and (previous := hit.get("pre_hit_last_known")):
            detail = f"{label} · last known before damage · {_percent(previous)} {_observation(previous)}"
            sources.append((previous["time_ms"], previous["event"], detail))
        elif key == "after":
            sources.append((hit["hit_ms"], hit["hit_event"], f"{label} · damage packet HP unavailable"))
    if hit.get("death_event") is not None:
        sources.append((hit["death_ms"], hit["death_event"], f'{name} · death linked to hit {hit["hit_event"]}'))
    if conflicts := hit.get("after_conflict_events"):
        detail = f'{label} · simultaneous HP readings disagree across events {", ".join(map(str, conflicts))}'
        sources.append((hit["hit_ms"], hit["hit_event"], detail))
    return sources

