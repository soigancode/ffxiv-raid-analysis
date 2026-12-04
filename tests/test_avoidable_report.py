import re
import unittest
from xml.etree import ElementTree as ET

from raid_analysis.reporting.avoidable_report import avoidable_diagram
from raid_analysis.reporting.brief import BriefEvent
from raid_analysis.reporting.html_report import _pull_diagrams
from raid_analysis.reporting.spatial_report import diagram_styles


def cast(event, name, point, shape, hits):
    return {'event': event, 'time_ms': 1000, 'name': name, 'position': point, 'shape': shape,
            'hit_players': len(hits), 'hits': hits}


def sample(event, at, player, xy):
    return {'event': event, 'time_ms': at, 'player': player, 'position': xy}


def hp(event, at, player, value):
    return {'event': event, 'time_ms': at, 'player': player, 'hp': value, 'max_hp': 100}


def diagram(frame):
    return {'name': 'Pattern', 'anchor': frame['casts'][0], 'map_frames': [frame]}


class AvoidableMapTests(unittest.TestCase):
    def setUp(self):
        self.result = {'pull': 5, 'player_names': {1: 'Example Ray', 2: 'Stone <Ash>'},
                       'player_jobs': {1: 'Paladin', 2: 'Scholar'}}
        hits = [{'event': 20, 'time_ms': 1500, 'player': 1, 'death_event': 21, 'avoidable_evidence': ['first']},
                {'event': 23, 'time_ms': 1600, 'player': 2, 'avoidable_evidence': ['second']}]
        cone = {'kind': 'cone', 'heading_deg': 0, 'half_angle_deg': 45, 'radius': None, 'status': 'conflict'}
        self.frame = {'casts': [cast(10, 'Sweep', [0, 0], cone, hits),
                                cast(11, 'Sweep', [0, 0], {**cone, 'heading_deg': 180}, [])],
                      'time_ms': 1000, 'players': [sample(5, 1000, 1, [0, -20]), sample(6, 1000, 2, [0, -35])],
                      'health': [hp(5, 1000, 1, 80), hp(6, 1000, 2, 95)], 'health_outcomes': [
                          {'cast_event': 10, 'hit_event': 20, 'hit_ms': 1500, 'name': 'Sweep', 'player': 1,
                           'death_event': 21, 'pre_hit': hp(18, 1475, 1, 80), 'after': hp(20, 1500, 1, 0)},
                          {'cast_event': 10, 'hit_event': 23, 'hit_ms': 1600, 'name': 'Sweep', 'player': 2,
                           'pre_hit': hp(19, 1480, 2, 95), 'after': hp(23, 1600, 2, 42)}]}

    def test_only_the_landed_sector_is_highlighted_north_up_and_clipped(self):
        doc = avoidable_diagram(diagram(self.frame), self.result, 0)
        svg = ET.fromstring(re.findall(r'<svg .*?</svg>', doc)[0])
        sectors = svg.findall('.//path[@data-kind="cone"]')
        self.assertEqual([s.get('class') for s in sectors], ['cast-footprint hit-shape', 'cast-footprint'])
        # A clockwise-from-north heading of zero puts the first 45° boundary north-west.
        coords = re.findall(r'M([\d.-]+) ([\d.-]+)L([\d.-]+) ([\d.-]+)', sectors[0].attrib['d'])[0]
        x, y, start_x, start_y = map(float, coords)
        self.assertGreater(y, start_y)
        self.assertAlmostEqual(x - start_x, y - start_y, places=2)
        self.assertNotIn('Outer reach unknown.', doc)
        self.assertIn('Unhit players were sampled inside', doc)
        self.assertIsNotNone(svg.find('defs/clipPath'))
        self.assertIn('Stone &lt;Ash&gt;', doc)

    def test_roster_keeps_snapshot_hp_and_marks_later_lethal_and_survived_hits(self):
        doc = avoidable_diagram(diagram(self.frame), self.result, 1)
        self.assertIn('>80%</td>', doc)
        self.assertIn('>+0.500s</span> Sweep</td>', doc)
        self.assertIn('>80% → 0%</td>', doc)
        self.assertIn('>95% → 42%</td>', doc)
        self.assertIn('class="map-warning-mark" aria-hidden="true">!</b> Avoidable hit', doc)
        self.assertIn('class="map-avoidable-mark" aria-hidden="true">!</b> Avoidable hit', doc)
        self.assertIn('Sweep · 2 avoidable hits · 1 lethal', doc)
        self.assertNotIn('map-dead-cross', doc)
        self.frame['casts'][0]['hits'] = [self.frame['casts'][0]['hits'][1]]
        self.frame['health_outcomes'] = [self.frame['health_outcomes'][1]]
        self.assertIn('<span><b class="map-avoidable-mark"', avoidable_diagram(diagram(self.frame), self.result, 1))
        self.frame['health_outcomes'][0]['after_conflict_events'] = [23, 24]
        self.assertNotIn('class="map-avoidable-mark"', avoidable_diagram(diagram(self.frame), self.result, 1))
        self.frame['casts'][0]['hits'][0]['survived'] = True
        self.assertIn('class="map-avoidable-mark"', avoidable_diagram(diagram(self.frame), self.result, 1))
        self.frame['casts'][0]['hits'][0].pop('survived')
        self.frame['health_outcomes'][0]['after'] = None
        self.assertNotIn('class="map-avoidable-mark"', avoidable_diagram(diagram(self.frame), self.result, 1))

    def test_facing_line_is_only_drawn_for_a_cast_with_unresolved_width(self):
        first, second = self.frame['casts']
        first['shape'].update(axis_model='alternating', facing_deg=60, heading_deg=90, half_angle_deg=19,
                              half_angle_bounds_deg=[18, 20], status='estimate')
        second['shape'] = {'kind': 'direction', 'heading_deg': 180, 'facing_deg': 180, 'status': 'unresolved'}
        doc = avoidable_diagram(diagram(self.frame), self.result, 0)
        svg = ET.fromstring(re.findall(r'<svg .*?</svg>', doc)[0])
        self.assertEqual(len(svg.findall('.//path[@data-kind="cone"]')), 1)
        self.assertEqual([ray.get('data-event') for ray in svg.findall('.//path[@data-kind="direction"]')],
                         ['11'])
        self.assertIn('<span class="facing-key">Recorded facing</span>', doc)
        self.assertIn('Cone width ≈38° (observed bounds 36.0–40.0°)', doc)
        self.assertNotIn('alternate between', doc)
        self.assertIn('Recorded facings only. Cone width unknown.', doc)
        second['shape'] = {**first['shape'], 'heading_deg': 180}
        fitted = avoidable_diagram(diagram(self.frame), self.result, 0)
        self.assertEqual(fitted.count('data-kind="cone"'), 2)
        self.assertNotIn('data-kind="direction"', fitted)
        self.assertNotIn('facing-key', fitted)

    def test_donut_leaves_a_hole_and_keeps_unresolved_companion_origin_visible(self):
        shape = {'kind': 'donut', 'inner_radius': 500, 'radius': 1000,
                 'inner_bounds': [400, 600], 'outer_bounds': [900, 1100], 'status': 'estimate'}
        self.frame['casts'] = [cast(13, 'Ring', [90, 90], shape, []), cast(14, 'Pulse', [30, 60], None, [])]
        self.frame['health_outcomes'] = []
        doc = avoidable_diagram(diagram(self.frame), self.result, 0)
        svg = ET.fromstring(re.findall(r'<svg .*?</svg>', doc)[0])
        ring, = svg.findall('.//path[@data-kind="donut"]')
        self.assertEqual(ring.get('fill-rule'), 'evenodd')
        self.assertEqual(ring.attrib['d'].count('M'), 2)
        bands = svg.findall('.//g[@class="map-log-only"]/circle[@class="map-aoe-band"]')
        self.assertEqual([b.get('data-edge') for b in bands], ['inner', 'outer'])
        # Both intervals span 200 log units; the outer midpoint is twice the inner midpoint.
        self.assertEqual(bands[0].get('stroke-width'), bands[1].get('stroke-width'))
        self.assertAlmostEqual(float(bands[0].attrib['r']) * 2, float(bands[1].attrib['r']), places=2)
        self.assertIn('inner edge 4.0–6.0 yalms', doc)
        self.assertIn('outer edge 9.0–11.0 yalms', doc)
        self.assertIn('Pulse · AoE shape unresolved', doc)
        self.assertEqual(len(svg.findall('g[@class="map-cast"]')), 2)

    def test_marks_keep_original_bracketing_samples_when_a_dodge_is_supported(self):
        circle = {'kind': 'circle', 'radius': 70, 'outer_bounds': [50, 90], 'status': 'estimate'}
        self.frame.update(casts=[cast(13, 'Pulse', [0, 0], circle, [])], health_outcomes=[],
                          players=[sample(4, 800, 1, [-2, 0]), sample(5, 1000, 2, [10, 0])],
                          next_positions=[sample(20, 1200, 1, [100, 0])])
        doc = avoidable_diagram(diagram(self.frame), self.result, 0)
        self.assertIn('<span class="dodge-key">Possible dodge · Example</span>', doc)
        self.assertIn('Position overlaps a missed AoE · Stone &lt;Ash&gt;.', doc)
        self.assertIn('sample-line-key', doc)
        self.assertIn('dodge-line-key', doc)
        self.assertIn('possible dodge at the closest bounded safe edge', doc)
        self.assertEqual(doc.count('class="map-clearance-point"'), 1)
        self.assertIn('class="map-disputed-dot"', doc)
        del circle['outer_bounds']
        unresolved = avoidable_diagram(diagram(self.frame), self.result, 0)
        self.assertNotIn('class="map-clearance-point"', unresolved)
        self.assertNotIn('class="dodge-key"', unresolved)
        self.assertNotIn('dodge-line-key', unresolved)
        self.assertIn('Position overlaps a missed AoE · Example, Stone &lt;Ash&gt;.', unresolved)

    def test_applied_damage_callout_selects_its_cast_and_ignores_an_unrelated_receipt(self):
        frames = [dict(self.frame, time_ms=800, casts=[cast(3, 'Sweep', [0, 0], None, [])]), self.frame]
        finding = dict(diagram(self.frame), map_frames=frames)
        self.result['avoidable_maps'] = [finding]
        direct = BriefEvent(1500, 'Sweep killed Example.', cast_event=20)
        unrelated = BriefEvent(1400, 'Another hit.', cast_event=20)
        doc, targets = _pull_diagrams(self.result, [direct, unrelated])
        self.assertEqual(targets, {direct: (0, 1)})
        self.assertRegex(doc, r'class="mechanic-diagram" open>')
        self.assertRegex(doc, r'id="map-5-0-time-1"[^>]+checked>')
        self.assertIn('value="1"]:checked', diagram_styles([self.result]))

    def test_ring_clearance_preserves_source_sample_and_same_time_packet_conflicts(self):
        ring = {'kind': 'donut', 'inner_radius': 4.5, 'radius': 10, 'status': 'estimate',
                'inner_bounds': [4, 5], 'outer_bounds': [8, 12]}
        disk = {'kind': 'circle', 'radius': 1.5, 'outer_bounds': [1, 2], 'status': 'estimate'}
        self.frame.update(casts=[cast(13, 'Ring', [0, 0], ring, []), cast(14, 'Disk', [20, 0], disk, [])],
                          players=[sample(4, 900, 1, [6, 0])], health_outcomes=[], position_conflicts=[
                              {'player': 2, 'time_ms': 950, 'events': [5, 6], 'readings': [
                                  {'event': 5, 'position': [5, 0], 'event_type': 'absorbed'},
                                  {'event': 6, 'position': [7, 0], 'event_type': 'damage'}]}])
        doc = avoidable_diagram(diagram(self.frame), self.result, 0)
        svg = ET.fromstring(re.findall(r'<svg .*?</svg>', doc)[0])
        clearance, = svg.findall('.//g[@class="map-clearance-point"]')
        self.assertEqual(clearance.attrib['data-cast-events'], '13 14')
        restored, = svg.findall('.//g[@class="map-log-only"]/line[@class="map-clearance-line"]')
        self.assertLess(float(restored.attrib['x2']), float(restored.attrib['x1']))
        points = svg.findall('.//g[@class="map-log-only"][@data-player="2"]/circle')
        self.assertEqual([p.get('data-event') for p in points], ['5', '6'])
        self.assertNotIn('position samples disagree', doc.lower())
        marker, = svg.findall('.//g[@id="map-5-0-frame-0-player-2"]')
        self.assertEqual(marker.get('data-position'), 'nearest')

        # A miss of the ring and a simultaneous hit by a disk require a
        # point satisfying both. Preserve any measured hit-check coordinate.
        self.frame['casts'][1].update(position=[4, 0], hits=[{'player': 1, 'event': 17,
            'time_ms': 1050, 'amount': 10}], hit_players=1)
        self.assertIn('class="map-clearance-point"', avoidable_diagram(diagram(self.frame), self.result, 0))
        self.frame['casts'][1]['hits'][0]['calculated'] = {'time_ms': 1000, 'position': [5, 0], 'event': 15}
        self.assertNotIn('class="map-clearance-point"', avoidable_diagram(diagram(self.frame), self.result, 0))

    def test_split_cone_volley_checks_each_recipient_at_its_own_cast(self):
        shape = {'kind': 'cone', 'heading_deg': 0, 'half_angle_deg': 35, 'half_angle_bounds_deg': [25, 45],
                 'radius': None, 'observed_reach': 100, 'status': 'estimate'}
        first = cast(10, 'Sweep', [0, 0], shape, [])
        second = cast(11, 'Sweep', [0, 0], {**shape, 'heading_deg': 180}, [])
        first['time_ms'] = 960
        self.frame.update(casts=[first, second], health_outcomes=[], players=[sample(4, 990, 1, [4, -8])])
        earlier = {'players': [sample(3, 900, 1, [5, -8])]}
        self.frame['cast_positions'] = {'960': earlier}
        doc = avoidable_diagram(diagram(self.frame), self.result, 0)
        svg = ET.fromstring(re.findall(r'<svg .*?</svg>', doc)[0])
        mark, = svg.findall('.//g[@class="map-clearance-point"]')
        self.assertEqual(mark.get('data-cast-events'), '10 11')
        self.assertIn('Cast packets 0:00.960–0:01.000 (40 ms). Party shown at 0:01.000.', doc)
        self.assertIn('cast at 0:00.960', doc)
        # A player outside both cones at the displayed time can overlap the
        # earlier cone at its own timestamp, without needing a displaced dot.
        self.frame['players'][0]['position'] = [20, 0]
        clear = avoidable_diagram(diagram(self.frame), self.result, 0)
        caption_text, = re.findall(r'<figcaption>.*?</figcaption>', clear)
        caption = ET.fromstring(caption_text)
        note = caption.find('p')
        assert note is not None
        self.assertIn('Clear at frame time · Example.', note.text or '')
        self.assertNotIn('Cast packets', note.text or '')
        detail = note.findtext("span[@class='map-log-only']", '')
        self.assertIn('Position overlaps a missed AoE at 0:00.960 · Example.', detail)
        self.assertIn('Cast packets 0:00.960–0:01.000', detail)
        self.assertNotIn('map-clearance-point', clear)
        self.frame['players'][0]['position'] = [4, -8]
        # The displayed dot still overlaps the earlier sector, but the
        # estimate at the actual earlier packet is safely due east.
        earlier['players'][0]['position'] = [20, 0]
        self.assertNotIn('map-clearance-point', avoidable_diagram(diagram(self.frame), self.result, 0))
        earlier['players'][0]['position'] = [5, -8]
        first['hit_players'] = None
        self.assertNotIn('map-clearance-point', avoidable_diagram(diagram(self.frame), self.result, 0))
        first['hit_players'] = 0
        shape['observed_reach'] = 5
        self.assertNotIn('map-clearance-point', avoidable_diagram(diagram(self.frame), self.result, 0))
        shape['observed_reach'] = 100
        second.update(hit_players=1, hits=[{'event': 15, 'player': 1, 'time_ms': 1420, 'amount': 10}])
        self.assertNotIn('map-clearance-point', avoidable_diagram(diagram(self.frame), self.result, 0))


if __name__ == '__main__':
    unittest.main()
