import re
import unittest
from xml.etree import ElementTree

from raid_analysis.reporting.map_health_report import consequence_row, delayed_consequences, impact_sources
from raid_analysis.reporting.spatial_report import mechanic_diagram


def sample(at, event, hp):
    return {"time_ms": at, "event": event, "hp": hp, "max_hp": 8000, "event_type": "damage",
            "resource_side": "target"}


def hit(event, player, at, **evidence):
    return {"name": "Surge <Test>", "cast_event": 21, "player": player, "hit_ms": at,
            "hit_event": event, "pre_hit": None, "after": None, **evidence}


def frame(at, outcomes=(), removals=(), casts=(), **evidence):
    return {"time_ms": at, "health_outcomes": list(outcomes), "removals": list(removals),
            "casts": list(casts), "radius": None, "players": [], **evidence}


def carrier(player, removal, cast, effect=52):
    refs = [f"Subject/fight 1/event {n}" for n in (removal, cast, effect)]
    return {"player": player, "removal_event": removal, "contact_status": "insufficient_positions",
            "evidence": refs, "followup": {"event": cast, "source": 9, "ability": 5, "name": "Surge <Test>",
                                           "time_ms": 2150, "effects": [{"player": player, "ability": 8, "event": effect}]}}


def chain(*carriers):
    return {"source": 9, "attack_id": 5, "effect_id": 8, "evidence": [r for c in carriers for r in c["evidence"]]}


class ConsequenceTests(unittest.TestCase):
    def test_only_linked_deaths_measured_losses_and_unique_closing_recipients_qualify(self):
        positive = sample(1600, 20, 6500)
        zero = sample(1700, 31, 0)
        death = hit(31, 1, 1700, death_event=41, death_ms=1800)
        measured = hit(32, 2, 1700, pre_hit=positive, after={**zero, "event": 32})
        closing = hit(33, 3, 1700)
        survived = hit(34, 4, 1700, pre_hit=positive, after=positive)
        disputed = hit(35, 5, 1700, pre_hit=positive, after=zero, after_conflict_events=[35, 36])
        still_zero = hit(36, 6, 1700, pre_hit=zero, after=zero)
        absorbed = hit(40, 9, 1700, pre_hit=positive, after=zero)
        unknown_amount = hit(45, 10, 1700, pre_hit=positive, after=zero)
        # Multiple packets from the same cast to one recipient do not identify
        # which hit was responsible. A closing overlap alone cannot credit either.
        uncertain = [hit(37, 7, 1700), hit(38, 7, 1701)]
        immediate = hit(39, 8, 1500, death_event=42, death_ms=1800)
        hits = [death, measured, closing, survived, disputed, still_zero, *uncertain, immediate, absorbed, unknown_amount]
        originals = [{"event": h["hit_event"], "player": h["player"],
                      "amount": {40: 0, 45: None}.get(h["hit_event"], 10)} for h in hits]
        frames = [frame(1500, hits, casts=[{"event": 21, "hits": originals}])]
        overlaps = [{"second_cast_event": 21, "closing": True, "players": [3, 7]},
                    {"second_cast_event": 21, "closing": False, "players": [4]},
                    {"second_cast_event": 22, "closing": True, "players": [5]}]
        by_origin = delayed_consequences({"map_frames": frames}, {"overlaps": overlaps})
        self.assertEqual(set(by_origin), {21})
        self.assertCountEqual([h["hit_event"] for h in by_origin[21]], [31, 32, 33])

    def test_unique_removal_precedes_cast_and_simultaneous_unrelated_events_do_not_acquire_credit(self):
        direct = hit(31, 1, 1900, death_event=41)
        other = hit(32, 2, 1900, cast_event=22, death_event=42)
        ambiguous = hit(33, 3, 2000, cast_event=23, death_event=43)
        frames = [
            frame(1500, [{**direct, "removal_event": 17}, other, {**ambiguous, "removal_event": 18}],
                  removals=[17, 18], casts=[{"event": 22}]),
            frame(1550, [direct, {**ambiguous, "removal_event": 19}],
                  removals=[19], casts=[{"event": 21}]),
            frame(1600, [ambiguous], casts=[{"event": 23}]),
            frame(1900, [direct, other], removals=[24]),
        ]
        carriers = [carrier(1, 17, 21), carrier(3, 18, 23), carrier(3, 19, 23)]
        finding = {"map_frames": frames, "carriers": carriers, "consequences": [chain(*carriers[1:])]}
        # The same cast following two independently witnessed status losses is
        # still an exact origin for its damage. Neither removal has unique credit.
        overlap = {"first_carrier": 1, "first_cast_event": 21, "carrier_removals": [{"event": 17, "player": 1}]}
        by_origin = delayed_consequences(finding, {"overlaps": [overlap]})
        self.assertEqual({origin: [h["hit_event"] for h in hits] for origin, hits in by_origin.items()},
                         {17: [31], 22: [32], 23: [33]})

    def test_candidate_removal_without_its_own_witness_uses_cast_only_including_same_time(self):
        resolving = carrier(1, 17, 21)
        mark = hit(31, 1, 1800, removal_event=17, death_event=41)
        finding = {"map_frames": [frame(1500, [mark], removals=[17], casts=[{"event": 21}])],
                   "carriers": [resolving]}
        other = carrier(2, 18, 22)
        for signature in ([], [chain(other)], [{**chain(resolving), "attack_id": 4}],
                          [{**chain(resolving), "evidence": [r.replace("fight 1", "fight 3") for r in resolving["evidence"]]}]):
            self.assertEqual(set(delayed_consequences({**finding, "consequences": signature}, {})), {21})
        verified = {**finding, "consequences": [chain(resolving)]}
        self.assertEqual(set(delayed_consequences(verified, {})), {17})
        # A second status with an independently witnessed removal feeding the
        # same original cast leaves the particular trigger unresolved.
        alternative = carrier(1, 16, 21)
        competing = {"carriers": [alternative], "consequences": [chain(alternative)]}
        self.assertEqual(set(delayed_consequences(verified, {"radial_findings": [verified, competing]})), {21})

    def test_rows_follow_each_recipient_only_on_the_original_removal_and_leave_snapshot_hp_intact(self):
        first = hit(31, 1, 2580, removal_event=17, pre_hit=sample(2500, 30, 6500),
                    after=sample(2580, 31, 0), death_event=41, death_ms=2700)
        second = hit(32, 2, 2625, removal_event=17, after=sample(2625, 32, 0),
                     death_event=42, death_ms=2800)
        other = hit(33, 3, 2580, cast_event=22, name="Separate", death_event=43, death_ms=3000)
        anchor = {"position": [0, 0], "time_ms": 1000, "event": 1, "ability": 3, "source": 9, "name": "Pulse"}
        coincident = {**anchor, "event": 19, "time_ms": 2000, "ability": 8, "name": "Other"}
        separate = {**anchor, "event": 22, "time_ms": 2150, "ability": 6, "name": "Separate"}
        delayed = {**anchor, "event": 21, "time_ms": 2150, "ability": 5, "name": "Surge <Test>"}
        frames = [frame(1000, casts=[anchor]), frame(1500),
                  frame(2000, [first, second], removals=[17], casts=[coincident],
                        health=[{**sample(1900, 10, 8000), "player": 1}, {**sample(1900, 11, 6200), "player": 2}]),
                  frame(2150, [first, second, other], removals=[19], casts=[delayed, separate]),
                  frame(2580, [first, other], removals=[18]), frame(2625, [second])]
        carriers = [carrier(1, 17, 21), {"player": 2, "removal_event": 18, "contact_status": "insufficient_positions"},
                    {"player": 3, "removal_event": 19, "contact_status": "insufficient_positions"}]
        finding = {"anchor": anchor, "onset_ms": 1500, "time_ms": 1250, "status_name": "Mark",
                   "map_frames": frames, "carriers": carriers, "consequences": [chain(carriers[0])],
                   "validation": {"player_timer_competitive": False}}
        result = {"pull": 1, "player_names": {1: "Fern", 2: "Ash", 3: "River"}, "player_jobs": {1: None, 2: None, 3: None}}
        html = mechanic_diagram(finding, result, 0)
        cause, = (label for label in re.findall(r'<label title="[^"]*"><input type="radio".*?</label>', html)
                  if 'id="map-1-0-time-2"' in label)
        self.assertIn('class="map-warning-mark"', cause)
        self.assertIn("Mark ended on Fern. Surge &lt;Test&gt; killed Fern, Ash.", cause)
        panels = [ElementTree.fromstring(s) for s in re.findall(r'<div class="map-frame" [^>]+>.*?</details></div>', html)]
        affected = [p for p in panels if p.findall(".//tr[@class='map-consequence']")]
        self.assertEqual([p.get("data-time-ms") for p in affected], ["2000", "2150"])
        fallback, = affected[1].findall(".//tr[@class='map-consequence']")
        self.assertEqual((fallback.get("data-for-player"), fallback.get("data-origin-event"),
                          fallback.get("data-hit-event")), ("3", "22", "33"))
        self.assertEqual("".join(fallback.itertext()).strip(), "+0.430s Separate (from cast) —")
        rows = affected[0].findall(".//tbody/tr")
        self.assertEqual([r.get("data-player") or r.get("data-for-player") for r in rows], ["1", "1", "2", "2", "3"])
        for member, consequence, expected_hp, event, text in (
                (rows[0], rows[1], "100%", "31", "+0.580s Surge <Test> 81.2% → 0%"),
                (rows[2], rows[3], "77.5%", "32", "+0.625s Surge <Test> — → 0%")):
            self.assertEqual(member.findtext("td[@class='map-hp']"), expected_hp)
            self.assertEqual(consequence.get("data-origin-event"), "17")
            self.assertEqual(consequence.get("data-hit-event"), event)
            label, hp_change, note = consequence.findall("td")
            heading, = member.findall("th")
            self.assertEqual([cell.get("headers") for cell in (label, hp_change, note)], [heading.get("id")] * 3)
            self.assertEqual(hp_change.get("class"), "map-hp")
            self.assertTrue((hp_change.text or "").endswith(" → 0%"))
            self.assertEqual(note.get("class"), "map-hit-note")
            self.assertEqual(note.get("colspan"), str(len(member.findall("td")) - 1))
            self.assertEqual("".join(consequence.itertext()).strip(), text)

        simultaneous = carrier(4, 20, 70)
        carriers.append(simultaneous)
        frames[2]["removals"].append(20)
        frames[2]["health_outcomes"].append(hit(72, 2, 2550, removal_event=20, cast_event=70,
                                                death_event=73, death_ms=2900))
        finding["consequences"] = [chain(carriers[0], simultaneous)]
        result["player_names"].update({1: "Fern Lake", 4: "Fern Hill"})
        shared = mechanic_diagram(finding, result, 0)
        selected, = (ElementTree.fromstring(s) for s in re.findall(r'<div class="map-frame" [^>]+>.*?</details></div>', shared)
                     if 'data-time-ms="2000"' in s)
        by_hit = {r.get("data-hit-event"): "".join(r.itertext()).strip() for r in selected.findall(".//tr[@class='map-consequence']")}
        self.assertEqual(by_hit, {"31": "+0.580s Surge <Test> (Fern Lake’s debuff) 81.2% → 0%",
                                  "32": "+0.625s Surge <Test> (Fern Lake’s debuff) — → 0%",
                                  "72": "+0.550s Surge <Test> (Fern Hill’s debuff) —"})

    def test_survived_avoidable_hits_show_each_original_cast_packet_under_its_recipient(self):
        anchor = {"position": [0, 0], "time_ms": 1000, "source": 9, "ability": 3, "event": 1, "name": "Beacon"}
        pulse = {**anchor, "time_ms": 2000, "name": "Pulse", "ability": 5}
        immediate = {"event": 23, "time_ms": 2000, "player": 1, "amount": 1200,
                     "avoidable_evidence": ["Subject/fight 1/event 23", "Subject/fight 2/event 54"]}
        delayed = {**immediate, "event": 27, "time_ms": 2375, "amount": 2400,
                   "avoidable_evidence": ["Subject/fight 1/event 27", "Subject/fight 2/event 55"]}
        routine = {"event": 28, "time_ms": 2500, "player": 2, "amount": 800}
        first = {**pulse, "event": 21, "instance": 1, "hits": [immediate], "hit_players": 1}
        second = {**pulse, "event": 22, "instance": 2, "position": [0, 80], "hits": [delayed, routine], "hit_players": 2}
        early_hp = hit(23, 1, 2000, name="Pulse", pre_hit=sample(1975, 20, 7200), after=sample(2000, 23, 6000))
        later_hp = hit(27, 1, 2375, name="Pulse", cast_event=22, pre_hit=sample(2300, 26, 4800),
                       after=sample(2375, 27, 2400))
        other_hp = hit(28, 2, 2500, name="Pulse", cast_event=22, pre_hit=sample(1900, 18, 8000),
                       after=sample(2500, 28, 7200))
        wave = frame(2000, [early_hp, later_hp, other_hp], casts=[first, second], removals=[19],
                     health=[{**sample(2000, 23, 6000), "player": 1}, {**sample(1900, 18, 8000), "player": 2}])
        finding = {"anchor": anchor, "onset_ms": 1500, "time_ms": 1200, "status_name": "Mark",
                   "carriers": [{"player": p, "removal_event": n, "contact_status": "insufficient_positions"}
                                for p, n in [(2, 19), (3, 25)]],
                   "map_frames": [frame(1000, casts=[anchor]), frame(1500), wave, frame(2375, [later_hp], removals=[25]),
                                  frame(2500, [other_hp])], "validation": {"player_timer_competitive": False}}
        result = {"pull": 1, "player_jobs": {1: None, 2: None, 3: None},
                  "player_names": {1: "Fern", 2: "Ash", 3: "River"}}

        def cast_display():
            html = mechanic_diagram(finding, result, 0)
            panels = [ElementTree.fromstring(s)
                      for s in re.findall(r'<div class="map-frame" [^>]+>.*?</details></div>', html)]
            self.assertEqual([p.get("data-time-ms") for p in panels], ["1000", "1500", "2000", "2375"])
            for other in (panels[0], panels[1], panels[3]):
                self.assertEqual(other.findall(".//tr[@class='map-consequence']"), [])
            panel = panels[2]
            self.assertEqual(panel.findtext(".//tr[@data-player='1']/td[@class='map-hp']"), "75%")
            changes = []
            player = None
            for row in panel.findall(".//tbody/tr"):
                if row.get("data-player"):
                    player = row.get("data-player")
                elif row.get("data-hit-event"):
                    self.assertEqual(row.get("data-for-player"), player)
                    changes.append((player, row.get("data-origin-event"), row.get("data-hit-event"),
                                    row.findtext(".//span[@class='clock']"), row.findtext("td[@class='map-hp']")))
            control, = (label for label in re.findall(r'<label title="[^"]*"><input type="radio".*?</label>', html)
                        if 'id="map-1-0-time-2"' in label)
            return changes, control

        changes, control = cast_display()
        survived = [("1", "21", "23", "+0.000s", "90% → 75%"), ("1", "22", "27", "+0.375s", "60% → 30%")]
        self.assertEqual(changes, survived)
        self.assertIn('class="map-avoidable-mark"', control)
        self.assertNotIn('class="map-warning-mark"', control)
        self.assertNotIn("lethal", control)
        self.assertNotIn("killed", control)

        routine.update(death_event=29, amount=8000)
        other_hp.update(death_event=29, death_ms=2600, after=sample(2500, 28, 0))
        changes, control = cast_display()
        self.assertEqual(changes, [*survived, ("2", "22", "28", "+0.500s", "100% → 0%")])
        self.assertIn('class="map-warning-mark"', control)
        self.assertNotIn('class="map-avoidable-mark"', control)

    def test_uncertain_hp_and_original_evidence_are_preserved(self):
        record = hit(23, 1, 1700, pre_hit=sample(1600, 19, 6500), after=sample(1700, 23, 0),
                     death_event=26, death_ms=1850, after_conflict_events=[23, 24])
        def rendered(h):
            return "".join(ElementTree.fromstring(consequence_row(h, 17, 1500, "player-1", 3)).itertext()).strip()

        self.assertEqual(rendered(record), "+0.200s Surge <Test> 81.2% → 0% conflicting readings")
        sources = impact_sources(record, {1: "Fern"})
        self.assertIn((1600, 19, "Surge <Test> on Fern · Last reading before damage · 81.2% · 6,500/8,000 HP"), sources)
        self.assertIn((1700, 23, "Surge <Test> on Fern · On damage · 0% · 0/8,000 HP"), sources)
        self.assertIn((1850, 26, "Fern · death linked to hit 23"), sources)
        self.assertIn((1700, 23, "Surge <Test> on Fern · simultaneous HP readings disagree across events 23, 24"), sources)
        record.pop("after_conflict_events")
        self.assertIn("— → <0.1%", rendered({**record, "pre_hit": None, "after": sample(1700, 23, 1)}))
        self.assertEqual("+0.200s Surge <Test> —", rendered({**record, "pre_hit": None, "after": None}))

    def test_missing_hit_resources_show_a_historical_reading_and_keep_the_actual_hit_unknown(self):
        previous = dict(sample(1500, 17, 6500), unavailable_ms=1600, unavailable_events=[18], conflicting_hp=False)
        record = hit(23, 1, 1700, pre_hit_last_known=previous, death_event=26, death_ms=1900)
        row = ElementTree.fromstring(consequence_row(record, 12, 1000, "member-1", 3))
        change, note = row.findall("td")[1:]
        self.assertEqual((change.text, (note.text or "").strip()), ("81.2% → 81.2%", "last known"))
        self.assertIn("before the hit at 0:01.500", change.get("title", ""))
        self.assertIn("HP on the damage packet unavailable", change.get("title", ""))
        evidence = impact_sources(record, {1: "Fern"})
        self.assertTrue(any(time == 1500 and event == 17 and "last known before damage" in text
                            for time, event, text in evidence))
        self.assertTrue(any(time == 1700 and event == 23 and "damage packet HP unavailable" in text
                            for time, event, text in evidence))
