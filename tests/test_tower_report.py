import re
import unittest
from xml.etree import ElementTree as ET

from raid_analysis.reporting.spatial_report import diagram_styles
from raid_analysis.reporting.tower_report import tower_diagram


def cast(event, at, name, xy, kind, target, hits):
    return {"event": event, "time_ms": at, "name": name, "position": xy, "target_kind": kind,
            "target": target, "hit_players": len({h["player"] for h in hits}), "hits": hits}


def sample(event, at, player, xy):
    return {"event": event, "time_ms": at, "player": player, "position": xy}


def hp(event, at, player, value):
    return {"event": event, "time_ms": at, "player": player, "hp": value, "max_hp": 100,
            "resource_side": "target", "event_type": "damage"}


class TowerReportTests(unittest.TestCase):
    def setUp(self):
        north = cast(10, 1000, 'Pulse', [0, -50], 'player', 2, [{'player': 2, 'event': 12, 'time_ms': 1050}])
        south = cast(11, 1000, 'Pulse', [0, 50], 'no_player', -1, [])
        north['direction'], south['direction'] = 'north', 'south'
        strike = cast(20, 2000, 'Rupture', [0, 50], 'other', 99,
                      [{'player': 1, 'event': 24, 'time_ms': 2250, 'amount': 900, 'death_event': 25}])
        self.wave = {'kind': 'towers', 'time_ms': 1000, 'towers': [north, south], 'casts': [north, south],
                     'players': [sample(5, 800, 1, [-20, 0]), sample(9, 1000, 2, [0, -47])],
                     'next_positions': [sample(13, 1200, 1, [20, 0])], 'health': [hp(7, 900, 1, 80)]}
        self.impact = {'kind': 'followup', 'time_ms': 2000, 'casts': [strike], 'towers': [north, south],
                       'players': [sample(21, 2000, 1, [15, 5])], 'health': [hp(21, 2000, 1, 70)],
                       'dead_positions': [{**sample(16, 1500, 2, [0, -40]), 'zero_event': 16, 'zero_ms': 1500}],
                       'zero_hp': [{'player': 2, 'event': 16, 'time_ms': 1500}], 'dead_players': [2],
                       'health_outcomes': [{'cast_event': 20, 'name': 'Rupture', 'hit_event': 24, 'player': 1,
                                            'hit_ms': 2250, 'pre_hit': hp(22, 2040, 1, 60), 'after': hp(24, 2250, 1, 0),
                                            'death_event': 25, 'death_ms': 2400}]}
        self.finding = {'name': 'Pulse', 'anchor': south, 'map_frames': [self.wave, self.impact]}
        self.result = {'pull': 6, 'player_names': {1: 'Example Ray', 2: 'Stone <Ash>'}, 'player_jobs': {2: 'Paladin'},
                       'tower_maps': [self.finding], 'wipe_sequence': {'closing_attack': {'event': 20, 'direct_deaths': 1,
                                       'missed_tower_soak': True, 'preceding': {'event': 11}}}}

    def test_equal_axes_shared_across_wave_and_followup_with_original_player_samples(self):
        html = tower_diagram(self.finding, self.result, 3)
        plots = [ET.fromstring(svg) for svg in re.findall(r'<svg .*?</svg>', html)]
        north, south = plots[0].findall("g[@class='tower-centre']")
        self.assertEqual((north.get('transform'), south.get('transform')), ('translate(160.00 15.00)', 'translate(160.00 283.00)'))
        self.assertEqual([north.findtext('text'), south.findtext('text')], ['N', 'S'])
        self.assertEqual(north.get('data-target-kind'), 'player')
        self.assertEqual(south.get('data-target-kind'), 'no_player')
        self.assertNotIn('class="map-aoe"', html)
        self.assertIn('North · Stone &lt;Ash&gt; (1 player hit)', html)
        self.assertIn('South · No player target (0 player hits)', html)
        self.assertIn('Tower radius unknown.', html)
        self.assertIn('Show log positions', html)
        self.assertNotIn('Position samples and events', html)
        self.assertNotIn('map-sources', html)
        historical = plots[1].findall("g[@class='tower-centre']")
        self.assertEqual([(t.get('transform'), t.get('data-earlier')) for t in historical],
                         [(north.get('transform'), 'true'), (south.get('transform'), 'true')])
        origin, = plots[1].findall("g[@class='map-cast']")
        self.assertEqual(origin.get('transform'), south.get('transform'))
        player, = plots[0].findall("g[@data-player='1']")
        self.assertEqual(player.get('data-position'), 'interpolated')
        estimated, = player.findall("g[@class='map-replay-only']/circle")
        self.assertEqual(estimated.get('cx'), '160.00')
        before, after = player.findall("g[@class='map-log-only']/circle")
        self.assertEqual((before.get('cx'), after.get('cx'), after.get('data-event')), ('106.40', '213.60', '13'))
        observed, = plots[0].findall("g[@data-player='2']")
        self.assertEqual(observed.get('data-position'), 'exact')
        self.assertIsNotNone(plots[1].find("g[@data-player='2']/path[@class='map-dead-cross']"))
        self.assertIn('Stone &lt;Ash&gt;', html)
        self.assertLess(html.index('data-role="Tank"'), html.index('data-role="Unknown role"'))
        self.assertIn('[data-player="1"]', diagram_styles([self.result]))

    def test_snapshot_hp_and_delayed_damage_have_independent_events(self):
        html = tower_diagram(self.finding, self.result, 3, 20, initially_open=False)
        self.assertIn('<details id="map-6-3" class="mechanic-diagram">', html)
        self.assertIn('aria-controls="map-6-3-frame-1" checked', html)
        self.assertIn('0:02.000 · Rupture</span>', html)
        main, = re.findall(r'<tr class="map-member[^>]+data-role="Unknown role"[^>]*>.*?</tr>',
                           html[html.index('<div class="map-frame" id="map-6-3-frame-1"'):])
        self.assertIn('>70%</td>', main)
        self.assertNotIn('Dead', main)
        self.assertIn('data-origin-event="20" data-hit-event="24"', html)
        self.assertIn('>+0.250s</span> Rupture', html)
        self.assertIn('>60% → 0%</td>', html)
        self.assertEqual(html.count('<b class="map-warning-mark"'), 2)
        self.assertIn('0:02.250', html)
        self.assertEqual(html.count('<div class="map-frame"'), 2)

    def test_radius_band_fits_each_cast_at_log_scale_and_ends_with_the_tower_wave(self):
        self.finding['radius_estimate'] = {'status': 'conditional', 'lower': 10, 'upper': 30}
        html = tower_diagram(self.finding, self.result, 3)
        wave, impact = [ET.fromstring(svg) for svg in re.findall(r'<svg .*?</svg>', html)]
        circles = wave.findall("circle[@class='tower-radius-band']")
        self.assertEqual([c.get('data-event') for c in circles], ['10', '11'])
        # World bounds -80..80 fit the 268 px plot. The edge can lie at any radius from 10 to 30.
        for circle, y in zip(circles, [65.25, 232.75], strict=True):
            self.assertEqual((float(circle.attrib['cx']), float(circle.attrib['cy'])), (160, y))
            r, half_width = float(circle.attrib['r']), float(circle.attrib['stroke-width']) / 2
            self.assertEqual((r - half_width, r + half_width), (16.75, 50.25))
        self.assertFalse(impact.findall("circle[@class='tower-radius-band']"))
        self.assertEqual(len(impact.findall("g[@class='tower-centre'][@data-earlier='true']")), 2)
        self.assertEqual(html.count('<p class="map-geometry-note">Shared radius ≈ 0.10–0.30 yalms.</p>'), 1)
        self.assertIn('0.2 yalms</text>', html)

    def test_unresolved_bounds_show_a_reason_and_preserve_centres(self):
        for status, expected in [('contradicted', 'No shared radius separates the recorded targets from nearby untargeted players.'),
                                 ('limited', 'Tower radius unknown.')]:
            with self.subTest(status=status):
                self.finding['radius_estimate'] = {'status': status, 'lower': 35, 'upper': 30}
                html = tower_diagram(self.finding, self.result, 3)
                self.assertIn(expected, html)
                self.assertNotIn('class="tower-radius-band"', html)
                self.assertIn('class="tower-centre"', html)

    def test_additional_recipients_explain_an_unresolved_radius(self):
        self.finding['radius_estimate'] = {
            'status': 'limited', 'reason': 'additional_recipients',
            'other_hits': [{'fight_id': 3, 'time_ms': 2900, 'cast_event': 35, 'hits': [[2, 37]]}]}
        html = tower_diagram(self.finding, self.result, 3)
        self.assertIn('Cast and hit targets differ. Tower radius unresolved.', html)
        self.assertNotIn('class="tower-radius-band"', html)

    def test_boss_moves_in_the_same_coordinate_system_as_the_towers(self):
        before = {'position': [110, -10], 'event': 6, 'time_ms': 800,
                  'resource_side': 'target', 'event_type': 'damage'}
        after = {**before, 'position': [130, 10], 'event': 14, 'time_ms': 1200, 'resource_side': 'source'}
        boss = {'name': 'Watcher <Prime>', 'actor': 40, 'instance': None, 'identity_time_ms': 100, 'identity_event': 1}
        self.wave['boss'] = {**boss, 'method': 'interpolated', 'position': [120, 0], 'samples': [before, after]}
        self.impact['boss'] = {**boss, 'method': 'held', 'position': [130, 10], 'samples': [after]}
        html = tower_diagram(self.finding, self.result, 3)
        plots = [ET.fromstring(svg) for svg in re.findall(r'<svg .*?</svg>', html)]
        wave, impact = [plot.findall("g[@class='map-boss']")[0] for plot in plots]
        self.assertEqual(wave.get('data-actor'), '40')
        self.assertIsNone(wave.get('data-instance'))
        # The whole sequence spans 150 log units on its longest axis, from -20 to 130.
        estimated, = wave.findall("g[@class='map-replay-only']/path")
        self.assertEqual(estimated.get('transform'), 'translate(276.13 149.00)')
        self.assertEqual([p.get('transform') for p in wave.findall("g[@class='map-log-only']/path")],
                         ['translate(258.27 131.13)', 'translate(294.00 166.87)'])
        held, = impact.findall('path')
        self.assertEqual(held.get('transform'), 'translate(294.00 166.87)')
        self.assertIn('Watcher &lt;Prime&gt; · last seen at 0:01.200', html)
        self.assertIn('<summary>Pulse <span class="clock">0:01.000</span></summary>', html)

    def test_conflicting_boss_coordinates_are_visible_only_as_original_samples(self):
        samples = [{'position': [x, 0], 'event': n, 'time_ms': 1000, 'event_type': 'damage', 'resource_side': 'target'}
                   for x, n in [(20, 7), (40, 8)]]
        self.wave['boss'] = {'name': 'Watcher', 'actor': 40, 'method': 'unknown', 'position': None,
                             'reason': 'Boss position samples disagree.', 'samples': samples}
        self.finding['map_frames'] = [self.wave]
        html = tower_diagram(self.finding, self.result, 3)
        plot = ET.fromstring(re.findall(r'<svg .*?</svg>', html)[0])
        self.assertFalse(plot.findall("g[@class='map-boss']"))
        self.assertEqual(len(plot.findall("g[@class='map-log-only']/path[@class='map-origin']")), 2)
        self.assertIn('<span>Boss position samples disagree.</span>', html)

    def test_uncertain_target_conflicting_positions_and_missing_hit_time(self):
        self.wave['towers'][1].update(target_kind='unknown', hit_players=None)
        self.wave['towers'][0]['hits'][0]['time_ms'] = None
        self.wave['position_conflicts'] = [{'player': 1, 'time_ms': 1000, 'events': [17, 18]}]
        self.wave['players'] = self.wave['players'][1:]
        self.finding['map_frames'] = [self.wave]
        self.result['wipe_sequence'] = None
        html = tower_diagram(self.finding, self.result, 0)
        self.assertNotIn('class="tower-empty-key"', html)
        self.assertIn('South · Target unknown (Player hits unknown)', html)
        self.assertIn('Position unknown for Example Ray.', html)
        self.assertIn('North · Stone &lt;Ash&gt; (1 player hit)', html)
        self.assertNotIn('class="map-warning-mark"', html)
        self.assertNotIn('id="map-6-0-frame-0-player-1"', html)

    def test_closest_observation_can_be_on_either_side_and_same_time_readings_keep_their_evidence(self):
        readings = [{'event': 8, 'position': [40, 0]}, {'event': 7, 'position': [10, 0]}]
        self.finding['map_frames'] = [self.wave]
        self.wave['players'] = self.wave['players'][1:]
        self.wave['next_positions'] = []
        # A player with disputed positions 20 ms before a cast also has an
        # original coordinate afterwards. Compare in time, not in map distance.
        for later, selected, x in [(1010, '10', '186.80'), (1020, '7', '133.20'), (1030, '7', '133.20')]:
            with self.subTest(later=later):
                self.wave['position_conflicts'] = [{'player': 1, 'time_ms': 980, 'events': [7, 8],
                    'readings': readings, 'following': sample(10, later, 1, [30, 0])}]
                html = tower_diagram(self.finding, self.result, 0)
                plot = ET.fromstring(re.findall(r'<svg .*?</svg>', html)[0])
                dot, = plot.findall('g[@data-position="nearest"]')
                self.assertEqual((dot.get('data-player'), dot.get('data-event')), ('1', selected))
                # The plot is centred at x=20; 100 log units span 268 pixels.
                replay, = dot.findall('g[@class="map-replay-only"]/circle')
                self.assertEqual(replay.attrib['cx'], x)
                self.assertEqual({s.get('data-event') for s in dot.findall('g[@class="map-log-only"]/circle')},
                                 {'7', '8', '10'})
                title = dot.findtext('title', '')
                self.assertIn('10 ms after snapshot' if selected == '10' else '20 ms before snapshot', title)
                self.assertIn(f'event {selected}', title)
                self.assertNotIn('position samples disagree', html.lower())

        # A unique earlier coordinate can also be the nearest when it is the
        # following timestamp whose readings disagree.
        self.wave['players'].append(sample(4, 997, 1, [22, 0]))
        self.wave['position_conflicts'] = [{'player': 1, 'time_ms': 1030, 'events': [7, 8], 'readings': readings}]
        html = tower_diagram(self.finding, self.result, 0)
        self.assertIn('data-event="4" data-position="nearest" data-time-ms="997"', html)
        self.assertIn('3 ms before snapshot', html)

    def test_simultaneous_casts_count_hits_on_the_same_recipient_separately(self):
        hits = [{'player': 1, 'event': 27, 'time_ms': 2300}]
        second = cast(23, 2000, 'Rupture', [0, -50], 'other', 99, hits)
        self.impact['casts'].append(second)
        self.assertIn('Rupture ×2 · 2 player hits', tower_diagram(self.finding, self.result, 0))
        second['hit_players'] = None
        second['hits'].append({'player': 1, 'event': 28, 'time_ms': 2320})
        self.assertIn('Rupture ×2 · At least 2 player hits', tower_diagram(self.finding, self.result, 0))

    def test_partial_count_keeps_a_confirmed_zero_damage_recipient(self):
        tower = self.wave['towers'][0]
        tower['hit_players'] = None
        tower['hits'][0]['amount'] = 0
        doc = tower_diagram(self.finding, self.result, 0)
        self.assertIn('North · Stone &lt;Ash&gt; (At least 1 player hit)', doc)
        self.assertIn('Tower · Stone &lt;Ash&gt; · At least 1 player hit', doc)
