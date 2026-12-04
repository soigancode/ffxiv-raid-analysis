"""Short reader-facing explanations of supported pull endings."""

from collections import defaultdict
from dataclasses import dataclass

from ..service import Record, enemy_label, player_label, remaining_effect_ms, short_player_labels


@dataclass(frozen=True)
class BriefEvent:
    time_ms: int
    text: str
    removal_event: int | None = None
    cast_event: int | None = None
    note: str | None = None

    @property
    def source_event(self) -> int | None:
        return self.removal_event if self.removal_event is not None else self.cast_event


def _names(players: list[int], labels: dict[int, str]) -> str:
    names = [player_label(player, labels) for player in players]
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} & {names[-1]}"


def _main_overlaps(result: Record, closing_count: int) -> list[Record]:
    groups: dict[tuple[int, int], list[Record]] = defaultdict(list)
    for finding in result.get("overlaps", []):
        if finding.get("closing"):
            groups[finding["ability"], finding["status_id"]].append(finding)

    def significance(group: list[Record]) -> tuple[int, int]:
        victims = {p for f in group for p in f["players"]}
        matched = {p for f in group if f["clears"] for p in f["players"]}
        return len(victims), len(matched)

    if not groups:
        return []
    ranked = sorted(groups.values(), key=significance, reverse=True)
    score = significance(ranked[0])
    # A small overlap may coexist with a larger closing loss. Equally supported
    # alternatives give us no basis for naming one attack or status as the main one.
    if score[0] < 2 or score[0] * 2 < closing_count or (len(ranked) > 1 and significance(ranked[1]) == score):
        return []
    return sorted(ranked[0], key=lambda f: (f["second_ms"], f["first_ms"]))


def _survived_with_wider_spacing(finding: Record) -> bool:
    gap = finding["second_ms"] - finding["first_ms"]
    return any(clear["gap_ms"] > gap for clear in finding["clears"])


def _repeat_event(group: list[Record], carrier: int | None, labels: dict[int, str]) -> tuple[BriefEvent, bool]:
    """Describe the repeat and flag early resolution when wider spacing succeeded on a matched clear."""
    removals = [f["carrier_removals"][1] for f in group if len(f.get("carrier_removals", [])) == 2]
    if carrier is not None and len(removals) == len(group):
        at = removals[0]["time_ms"]
        if all(r["player"] == carrier and r["time_ms"] == at for r in removals):
            effects = {r["active_effect"]["name"] if r["active_effect"] else None for r in removals}
            effect = effects.pop() if len(effects) == 1 else None
            detail = f"{player_label(carrier, labels)}’s debuff ended"
            if effect:
                remainders = {remaining_effect_ms(r) for r in removals}
                remaining = remainders.pop() if len(remainders) == 1 else None
                if remaining is None:
                    detail += f" during {effect}"
                else:
                    timer = f"{remaining / 1000:.2f} s" if remaining >= 10 else "<0.01 s"
                    detail += f" with {timer} of {effect} left"
            sources = {r.get("event") for r in removals}
            source = sources.pop() if len(sources) == 1 else None
            return BriefEvent(at, detail + ".", source), bool(effect) and all(_survived_with_wider_spacing(f) for f in group)
    hit = group[0]
    targets = list(dict.fromkeys(p for f in group for p in f["players"]))
    description = f"Repeat {hit['name']} on {_names(targets, labels)} during {hit['status']}."
    return BriefEvent(hit["second_ms"], description, cast_event=hit["second_cast_event"]), False


def _repeat_events(findings: list[Record], labels: dict[int, str]) -> list[tuple[int | None, BriefEvent, bool]]:
    casts: dict[int, list[Record]] = defaultdict(list)
    for finding in findings:
        casts[finding["second_cast_event"]].append(finding)
    resolved = []
    for group in casts.values():
        holders = {f.get("second_carrier") for f in group}
        carrier = holders.pop() if len(holders) == 1 else None
        event, early = _repeat_event(group, carrier, labels)
        resolved.append((carrier, event, early))
    return resolved


def early_removal_events(findings: list[Record]) -> set[int]:
    """Return original removal events with the same early-resolution proof used by the brief."""
    repeats = _repeat_events([f for f in findings if "second_cast_event" in f], {})
    return {event.removal_event for _, event, early in repeats if early and event.removal_event is not None}


def _overlap_brief(findings: list[Record], roster: dict[int, str]) -> tuple[str, list[BriefEvent]]:
    labels = short_player_labels(roster)
    victims = {player for f in findings for player in f["players"]}
    loss = f"{findings[0]['name']} overlap killed {len(victims)}"
    repeats = _repeat_events(findings, labels)
    carriers = [carrier for carrier, _, _ in repeats if carrier is not None]
    events = [event for _, event, _ in repeats]

    if len(carriers) == len(repeats):
        unique = list(dict.fromkeys(carriers))
        subject = "debuff" if len(repeats) == 1 else "debuffs"
        timing = "too early" if all(early for _, _, early in repeats) else "second"
        cause = f"{_names(unique, labels)}’s {subject} ended {timing}"
    else:
        cause = "Second carrier unclear" if len(repeats) == 1 else "Second carriers unclear"
    return f"{cause} · {loss}", sorted(events, key=lambda e: e.time_ms)[:3]


def _closing_brief(result: Record, sequence: Record, headline: str) -> tuple[str, list[BriefEvent]]:
    attack = sequence.get("closing_attack")
    if not attack:
        losses = sequence.get("opening_avoidable_losses")
        if losses:
            labels = short_player_labels(result.get("player_names", {}))
            names = _names([loss["player"] for loss in losses], labels) if len(losses) <= 2 else f"{len(losses)} players"
            abilities = {loss["name"] for loss in losses}
            cause = next(iter(abilities)) if len(abilities) == 1 else "AoEs"
            callout = f"{names} died to avoidable {cause}"
            events = [BriefEvent(loss["time_ms"], f"{player_label(loss['player'], labels)} died to "
                                 f"{loss['name']} · avoidable hit.", cast_event=loss["event"]) for loss in losses]
            last_death = max(loss["death_ms"] for loss in losses)
            remaining = [row for row in sequence.get("events", []) if row["first_ms"] > last_death]
            if any(row["text"] == sequence["summary"] for row in remaining):
                callout += " · " + sequence["summary"].rstrip(".")
            events.extend(BriefEvent(row["first_ms"], row["text"]) for row in remaining)
            return callout, events[:3]
        rows = [BriefEvent(row["first_ms"], sequence["summary"] if sequence["kind"] == "party_loss" else row["text"])
                for row in sequence.get("events", [])[:3]]
        return headline, rows

    events = []
    prior = attack["preceding"]
    if attack["missed_target"]:
        other = "The other cast" if len(prior["companions"]) == 1 else "Another cast"
        side = prior.get("relative_to_companion")
        label = f"{side.capitalize()} {prior['name']}" if side else prior["name"]
        detail = f"{label} hit nobody. {other} targeted a player."
        note = None
        if attack["possible_soak"] and 2 * attack["direct_deaths"] >= sequence["closing_deaths"]:
            if attack.get("missed_tower_soak"):
                tower = f"{prior['name']} {side}" if side else prior["name"]
                usual = attack.get("usual_soaker")
                if usual and usual["player"] is not None:
                    name = player_label(usual["player"], short_player_labels(result.get("player_names", {})))
                    tower += f", usually {name}"
                    position = usual["position"]
                    spot = f"{position} tower" if position in ("inner", "outer") else "tower"
                    scope = "other pulls with a confirmed soak" if usual["unresolved"] else "comparable pulls"
                    detail = (f"Wave {usual['wave']} {spot} missed. {name} soaked it on "
                              f"{usual['support']}/{usual['observed']} {scope}.")
                    if usual.get("availability") == "dead":
                        detail += f" {name} was already dead."
                headline = f"Missed tower soak ({tower}) · {attack['name']} killed {attack['direct_deaths']}"
            controls = prior["comparisons"]
            note = (f"On other comparable pulls, {attack['name']} followed "
                    f"{controls['no_player']['followed']}/{controls['no_player']['casts']} casts with no player target "
                    f"and {controls['player']['followed']}/{controls['player']['casts']} casts targeting a player.")
        events.append(BriefEvent(prior["time_ms"], detail, cast_event=prior["event"], note=note))

    caster = enemy_label(attack["source"], result.get("enemy_names", {}), disambiguate=False)
    location = " from the same spot" if attack["missed_target"] else ""
    hits = attack["hit_players"]
    victims = f"{hits} hit, " if hits is not None else ""
    events.append(BriefEvent(attack["time_ms"], f"{caster} cast {attack['name']}{location} → "
                             f"{victims}{attack['direct_deaths']} killed.", cast_event=attack["event"]))
    for group in attack["status_losses"]:
        count, traced = group["credited"], group["traced"]
        noun = "death" if count == 1 else "deaths"
        events.append(BriefEvent(group["first_ms"], f"{count} {noun} credited to {group['name']} · "
                                 f"{traced} traced to {attack['name']}."))
    events.extend(BriefEvent(row["first_ms"], row["text"]) for row in attack["other_losses"])
    return headline, sorted(events[:3], key=lambda event: event.time_ms)


def pull_brief(result: Record) -> tuple[str, list[BriefEvent]]:
    """Return a raid callout and up to three pull-relative events for the first expansion."""
    outcome = result["outcome"]
    headline = result["summary"].removeprefix(outcome.capitalize() + ".").strip()
    events: list[BriefEvent] = []
    sequence = result.get("wipe_sequence") or {}
    if outcome == "wipe":
        if sequence.get("kind") == "wipe_call" or result.get("wipe_called"):
            headline = "Wipe called"
            for row in result.get("timeline", []):
                if row.get("kind") == "wipe_call":
                    events.append(BriefEvent(row["time_ms"], "Wipe called."))
                    break
        elif result.get("root_cause"):
            headline = result["root_cause"]
        elif sequence:
            headline = f"Wipe trigger unknown · {headline.rstrip('.')}"
            if sequence.get("kind") in {"linked_losses", "party_loss"} and sequence.get("closing_deaths"):
                findings = _main_overlaps(result, sequence["closing_deaths"])
                if findings:
                    headline, events = _overlap_brief(findings, result.get("player_names", {}))
                else:
                    headline, events = _closing_brief(result, sequence, headline)
    elif outcome != "clear":
        for circle in result.get("radial_findings", [])[:2]:
            anchor = circle["anchor"]
            description = f"{anchor['name']} · Possible expanding circle."
            if circle["validation"]["player_timer_competitive"]:
                description += " Player timing also fits."
            events.append(BriefEvent(anchor["time_ms"], description, cast_event=anchor.get("event")))
    if result.get("responsibility"):
        headline = f"{headline} · {result['responsibility']}"
    return headline, events
