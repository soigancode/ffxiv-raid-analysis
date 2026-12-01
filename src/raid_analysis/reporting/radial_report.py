"""Describe a fitted expanding circle alongside the combat events used to check it."""

from collections import defaultdict

from ..service import Record, player_label


def circle_summary(finding: Record) -> str:
    text = (f"Players farther from the recorded cast position generally lost {finding['status_name']} later. "
            f"The fitted circle expanded at {finding['speed_per_second']:.3g} FF Logs coordinate units per second.")
    others = finding.get("alternative_anchors", [])
    if others:
        names = ", ".join(dict.fromkeys(a["name"] for a in others))
        text += f" Other cast origins fit similarly ({names})."
    return text


def consequence_text(chain: Record) -> str:
    span = chain["duration_range_ms"]
    duration = ""
    if span is not None:
        low, high = span
        seconds = f"{low / 1000:g}" if low == high else f"{low / 1000:g}–{high / 1000:g}"
        duration = f" (logged duration {seconds} s)"
    return (f"After {chain['subject_matches']} of {chain['subject_removals']} eligible removals, "
            f"{chain['attack_name']} damaged the carrier and applied or refreshed {chain['effect_name']}{duration}. "
            f"Comparison pulls had {chain['peer_matches']} matches in {chain['peer_removals']} eligible removals, "
            f"with matches in {chain['peer_pulls']} other pulls.")


def circle_validation(finding: Record) -> str:
    scores = finding["validation"]
    comparisons = [f"circle {scores['radial_mae_ms']} ms", f"shared timer {scores['timer_mae_ms']} ms",
                   f"straight front {scores['plane_mae_ms']} ms"]
    if scores.get("player_timer_mae_ms") is not None:
        comparisons.append(f"per-player timer {scores['player_timer_mae_ms']} ms")
    if scores.get("adjusted_player_mae_ms") is not None:
        comparisons.append(f"per-player timing adjusted for distance {scores['adjusted_player_mae_ms']} ms")
    text = (f"Mean timing error across {scores['peer_pulls']} other pulls "
            f"({scores['samples']} samples) · " + ", ".join(comparisons) + ".")
    if scores["player_timer_competitive"]:
        text += " This party’s usual timing also predicts the removals."
    checked = [c for c in finding["carriers"] if c["consistent"] is not None]
    matching = sum(c["consistent"] is True for c in checked)
    bracketed = sum(c["contact_status"] == "bracketed" for c in checked)
    return (f"{text} On this occurrence, {matching} of {len(checked)} checked removals fit the timing. "
            f"Position samples bracket a first crossing for {bracketed} of {len(finding['carriers'])} carriers.")


def _packet_lines(packet: Record, names: dict[int, str], evidence: list[str]) -> list[tuple[int, str, list[str]]]:
    """Keep each packet observation at its own time and cite its cast and event records."""
    groups: dict[tuple[int, int, str, int | None], list[Record]] = defaultdict(list)
    for hit in packet["hits"]:
        groups[hit["time_ms"], packet["ability"], f'{packet["name"]} hit', None].append(hit)
    for effect in packet["effects"]:
        verb = {"refreshdebuff": "refreshed on", "applydebuffstack": "gained a stack on"}.get(effect["kind"], "applied to")
        key = effect["time_ms"], effect["ability"], f'{effect["name"]} {verb}', effect.get("duration_ms")
        groups[key].append(effect)
    lines = []
    for (at, _, action, duration), records in groups.items():
        recipients = ", ".join(player_label(p, names) for p in sorted({r["player"] for r in records}))
        length = f" (logged duration {duration / 1000:g} s)" if duration is not None else ""
        events = {packet["event"], *(r["event"] for r in records)}
        suffixes = tuple(f"/event {n}" for n in events)
        refs = [ref for ref in evidence if ref.endswith(suffixes)]
        lines.append((at, f"{action} {recipients}{length}.", refs))
    return lines


def contact_lines(finding: Record, names: dict[int, str]) -> list[tuple[int, str, list[str]]]:
    rows = []
    for carrier in finding["carriers"]:
        removed = carrier["removal_ms"]
        if removed is None:
            continue
        actor = player_label(carrier["player"], names)
        contact = carrier["contact_status"]
        if contact == "bracketed":
            first, last = carrier["crossing_ms"]
            rows.append((first, f"{actor} · first crossing bracketed within the next {last - first} ms.",
                         carrier["evidence"]))
            detail = ""
        elif contact == "earlier_inside":
            detail = "Already sampled inside the fitted circle with the status active."
        elif contact == "timing_mismatch":
            detail = "Outside the predicted timing."
        elif contact == "excluded":
            reason = carrier["excluded"]
            detail = {"dispel": "Dispel recorded during this status interval.",
                      "possible_expiry": "Possible status expiry."}.get(
                          reason, "Excluded from the contact estimate.")
        else:
            detail = "First crossing unresolved."
        text = f"{finding['status_name']} ended on {actor}."
        if detail:
            text += f" {detail}"
        rows.append((removed, text, carrier["evidence"]))
        packet = carrier["followup"]
        if packet:
            rows.extend(_packet_lines(packet, names, carrier["evidence"]))
    return sorted(rows, key=lambda row: row[0])
