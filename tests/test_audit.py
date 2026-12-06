"""Gauge audit rounds: parallel blockage explanations, late gauges and settlement."""
from contextlib import closing
from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import sysconfig
import unittest

from touchdown_ledger.audit import audit
from touchdown_ledger.inputs import Rejected
from touchdown_ledger.service import seed, show, submit
from touchdown_ledger.store import Records, connect, initialize


def ab_seed(case):
    return {
        'case': case,
        'sections': [
            dict(section='A', start=0, end=10, width=10, M=0, W=1, D=0, s=1, g=1, b=0),
            dict(section='B', start=10, end=20, width=10, M=0, W=1, D=0, s=1, g=1, b=0),
        ],
        'devices': ['meter'],
        'aircraft': {'trainer': {'q': 8000, 'p': {'A': '1/2', 'B': '1/2'}}},
    }


POINTS = {'A': dict(r='7/8', v=40, T=20), 'B': dict(r='7/8', v=40, T=20)}


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ledger.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.case = 'audit-case'
        self.counter = 0
        seed(self.db, ab_seed(self.case))

    def event(self, action, payload, minute=None):
        self.counter += 1
        current = show(self.db, self.case)
        want = current['minute'] + int(action == 'drain.minute') if minute is None else minute
        key = f'e{self.counter}'
        return dict(case=self.case, request=key, fact=key, action=action, payload=payload,
                    version=current['version'], minute=want)

    def call(self, action, **payload):
        return submit(self.db, self.event(action, payload))

    def refuse(self, action, **payload):
        result = submit(self.db, self.event(action, payload))
        self.assertFalse(result['ok'], result)
        return result

    def rain_minute_setup(self):
        """60 mm/h for minutes 0..2, zero rain 2..4, closing minute 1, both measured OPEN."""
        self.call('drain.rain', rain='wet', start=0, end=2, I=60)
        self.call('drain.rain', rain='dry', start=2, end=4, I=0)
        first = self.call('drain.minute')
        self.call('assure.calibrate', device='meter', z=0, u=1)
        for key in ('A', 'B'):
            result = self.call('assure.measure', section=key, device='meter', points=POINTS)
            self.assertEqual(result['states'][key]['state'], 'OPEN')
        self.assertEqual(F(first['details']['postings'][0]['after_mm']), 1)
        return first

    def open_round(self, policy='trajectory', audit='round-1'):
        return self.call('drain.audit_open', audit=audit, policy=policy,
                         sections=['A', 'B'],
                         sets=[{'A': 0, 'B': '1/2'}, {'A': '1/2', 'B': 0}])

    def state(self, key):
        snap = show(self.db, self.case)
        return next(s for s in snap['sections'] if s['section'] == key)

    def test_walkthrough_trajectory_policy_reuses_minute_one_measurement(self):
        self.rain_minute_setup()
        opened = self.open_round('trajectory')
        self.assertEqual(opened['details']['alive'], ['p0', 'p1'])
        self.call('drain.minute')
        store = Records(self.db, self.case)
        paths = store.all('audit_paths', audit='round-1')
        self.assertEqual({(row['path'], str(row['after_mm']['A']), str(row['after_mm']['B']))
                          for row in paths},
                         {('p0', '1', '3/2'), ('p1', '3/2', '1')})
        # Ordinary water postings keep the ledger groove value but flag the disputed sections.
        for row in store.all('water'):
            if row['minute'] == 2:
                self.assertTrue(row['pending'])
                self.assertFalse(row['projected'])
                self.assertEqual(F(row['b']), 0)
        gauge = self.call('drain.gauge', gauge='g-b-2', section='B', minute=2, W='3/2')
        self.assertEqual((gauge['details']['matched'], gauge['details']['contradicted']),
                         (['p0'], ['p1']))
        settled = self.call('drain.settle', audit='round-1')
        found = {row['section']: row for row in settled['details']['adjustments']}
        self.assertEqual((F(found['A']['found_W']), F(found['A']['found_b']), found['A']['source']),
                         (1, 0, 'projection'))
        self.assertEqual((str(found['B']['found_W']), str(found['B']['found_b']),
                          found['B']['source'], found['B']['gauge']),
                         ('3/2', '1/2', 'gauge', 'g-b-2'))
        self.assertEqual((F(self.state('A')['W']), F(self.state('B')['W'])), (1, F('3/2')))
        self.assertEqual((F(self.state('A')['b']), F(self.state('B')['b'])), (0, F('1/2')))
        # Trajectory policy: A never changed depth and had no wet start; the old measurement stands.
        self.assertEqual((self.state('A')['state'], self.state('A')['reasons']), ('OPEN', []))
        # B had its groove value disproved, so the rain measurement can never be carried over.
        self.assertEqual(self.state('B')['state'], 'NEEDS_TEST')
        self.assertIn('GROOVE_REVISED', self.state('B')['reasons'])
        handover = self.call('assure.handover')
        # Minute 3 normal closing uses the corrected grooves and depths: A 0, B 1.
        self.call('drain.minute')
        self.assertEqual((F(self.state('A')['W']), F(self.state('B')['W'])), (0, 1))
        # After the dry minute A has now changed depth and needs a fresh measurement too.
        self.assertEqual(self.state('A')['state'], 'NEEDS_TEST')
        self.assertIn('WATER_CHANGED', self.state('A')['reasons'])
        # The minute-2 handover remains queryable exactly as signed.
        old = show(self.db, self.case, at=(handover['minute'], handover['seq']))
        old_a = next(s for s in old['sections'] if s['section'] == 'A')
        self.assertEqual(old_a['state'], 'OPEN')
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_coverage_policy_requires_gauge_for_every_audited_minute(self):
        self.rain_minute_setup()
        self.open_round('coverage')
        self.call('drain.minute')
        self.call('drain.gauge', gauge='g-b-2', section='B', minute=2, W='3/2')
        self.call('drain.settle', audit='round-1')
        a_state, b_state = self.state('A'), self.state('B')
        self.assertEqual(a_state['reasons'], ['GAUGE_COVERAGE_GAP'])
        self.assertEqual(a_state['evidence']['audit_missing_minutes'], [2])
        self.assertEqual(b_state['reasons'], ['GROOVE_REVISED'])
        self.call('drain.minute')
        self.assertEqual(self.state('A')['reasons'], ['GAUGE_COVERAGE_GAP'])
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_late_gauge_one_minute_after_observation_is_accepted(self):
        self.rain_minute_setup()
        self.open_round()
        self.call('drain.minute')  # close minute 2, case minute is 2
        self.call('drain.minute')  # close minute 3, case minute is 3
        # The reading for minute 2 arrives during the next minute 3, the single lag minute.
        late = self.call('drain.gauge', gauge='g-b-late', section='B', minute=2, W='3/2')
        self.assertTrue(late['ok'], late)
        self.assertEqual(late['details']['received_minute'], 3)
        # Settlement inside the supplementary window uses the minute-2 ascertained depths.
        self.call('drain.settle', audit='round-1')
        self.assertEqual(F(self.state('B')['W']), F('3/2'))

    def test_gauge_outside_window_and_contradiction_are_refused(self):
        self.rain_minute_setup()
        self.open_round()
        self.call('drain.minute')  # close minute 2
        self.call('drain.minute')  # close minute 3
        self.call('drain.minute')  # close minute 4, a minute-2 reading is now two minutes stale
        stale = submit(self.db, self.event(
            'drain.gauge', dict(gauge='late', section='B', minute=2, W='3/2'), minute=4))
        self.assertFalse(stale['ok'])
        self.assertEqual(stale['code'], 'GAUGE_WINDOW')
        # A reading that eliminates every surviving explanation is returned, keeping prior facts.
        bad = submit(self.db, self.event(
            'drain.gauge', dict(gauge='wrong', section='B', minute=3, W=2), minute=4))
        self.assertEqual(bad['code'], 'GAUGE_CONTRADICTION')
        self.assertEqual(Records(self.db, self.case).all('gauges'), [])
        # A consistent minute-4 reading still works and the round settles inside its window.
        good = submit(self.db, self.event(
            'drain.gauge', dict(gauge='good', section='B', minute=4, W='1/2'), minute=4))
        self.assertTrue(good['ok'], good)
        self.call('drain.settle', audit='round-1')
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_duplicate_section_minute_reading_and_gauge_id_conflict(self):
        self.rain_minute_setup()
        self.open_round()
        self.call('drain.minute')
        self.call('drain.gauge', gauge='g1', section='B', minute=2, W='3/2')
        dup = self.refuse('drain.gauge', gauge='g2', section='B', minute=2, W='3/2')
        self.assertEqual(dup['code'], 'GAUGE_DUPLICATE')
        same_id = self.refuse('drain.gauge', gauge='g1', section='A', minute=2, W=1)
        self.assertEqual(same_id['code'], 'GAUGE_ID_EXISTS')

    def test_gauge_window_rejects_round_minute_and_future_observations(self):
        self.rain_minute_setup()
        self.open_round()
        # A reading at the opening minute is outside the post-opening observation window.
        at_open = self.refuse('drain.gauge', gauge='g0', section='B', minute=1, W=1)
        self.assertEqual(at_open['code'], 'GAUGE_WINDOW')
        self.call('drain.minute')  # case minute 2
        # A reading for a minute that has not closed yet cannot be matched.
        future = self.refuse('drain.gauge', gauge='gf', section='B', minute=3, W=1)
        self.assertEqual(future['code'], 'GAUGE_WINDOW')

    def test_disputed_sections_reject_normal_groove_changes_while_round_open(self):
        self.rain_minute_setup()
        self.open_round()
        locked = self.refuse('drain.inspect', section='A', source='survey', b='1/2')
        self.assertEqual(locked['code'], 'AUDIT_SECTION_LOCKED')
        # Sections outside the dispute keep following the ordinary process.
        other = self.call('drain.inspect', section='B', source='survey', b=0)
        # B is also disputed in this round, so it must be locked as well.
        self.assertFalse(other['ok'])
        self.assertEqual(other['code'], 'AUDIT_SECTION_LOCKED')

    def test_unresolved_round_expires_without_auto_settlement_and_keeps_pending_flag(self):
        self.rain_minute_setup()
        self.open_round()
        for closed in (2, 3, 4):  # the three observed minutes
            self.call('drain.minute')
        store = Records(self.db, self.case)
        self.assertEqual(store.get('audits', 'round-1')['state'], 'OPEN')
        # With both explanations still alive, settlement cannot post the values deterministically.
        unresolved = self.refuse('drain.settle', audit='round-1')
        self.assertEqual(unresolved['code'], 'AUDIT_UNRESOLVED')
        # The handover must continue advertising the pending water audit.
        handover = self.call('assure.handover')
        a_state = next(s for s in handover['details']['sections'] if s['section'] == 'A')
        self.assertEqual(a_state['state'], 'NEEDS_TEST')
        self.assertIn('WATER_AUDIT_PENDING', a_state['reasons'])
        # A late credential arriving in the supplementary window can still resolve it.
        reading = submit(self.db, self.event(
            'drain.gauge', dict(gauge='g-b-4', section='B', minute=4, W='1/2'), minute=4))
        self.assertTrue(reading['ok'])
        self.call('drain.settle', audit='round-1')
        self.assertEqual(store.get('audits', 'round-1')['state'], 'SETTLED')

    def test_settle_window_closes_after_supplementary_minute(self):
        self.rain_minute_setup()
        self.open_round()
        self.call('drain.rain', rain='tail', start=4, end=7, I=0)
        for closed in (2, 3, 4):
            self.call('drain.minute')
        self.call('drain.minute')  # case minute 5: still inside the supplementary window
        # The window ends at opened(1) + 3 observed + 1 lag = minute 5; minute 6 is past it.
        self.call('drain.minute')
        expired = self.refuse('drain.settle', audit='round-1')
        self.assertEqual(expired['code'], 'AUDIT_SETTLE_WINDOW')

    def test_open_validation_ranges_and_replay_semantics(self):
        self.rain_minute_setup()
        self.assertEqual(self.refuse('drain.audit_open', audit='bad', policy='trajectory',
                                     sections=['A'], sets=[{'A': 0}])['code'],
                         'AUDIT_SECTION_RANGE')
        self.assertEqual(self.refuse('drain.audit_open', audit='bad', policy='trajectory',
                                     sections=['A', 'B'], sets=[{'A': 0, 'B': 0}])['code'],
                         'AUDIT_SET_LIMIT')
        self.assertEqual(self.refuse('drain.audit_open', audit='bad', policy='strict',
                                     sections=['A', 'B'],
                                     sets=[{'A': 0, 'B': 0}, {'A': 1, 'B': 1}])['code'],
                         'AUDIT_POLICY')
        self.assertEqual(self.refuse('drain.audit_open', audit='bad', policy='trajectory',
                                     sections=['A', 'B'],
                                     sets=[{'A': 0, 'B': 0}, {'A': 0, 'B': 0}])['code'],
                         'AUDIT_DUPLICATE_SET')
        self.open_round()
        second = self.refuse('drain.audit_open', audit='round-2', policy='trajectory',
                             sections=['A', 'B'],
                             sets=[{'A': 0, 'B': 0}, {'A': 1, 'B': 1}])
        self.assertEqual(second['code'], 'AUDIT_OPEN_EXISTS')
        # Re-sending an accepted settlement fact returns the original receipt.
        self.call('drain.minute')
        self.call('drain.gauge', gauge='g', section='B', minute=2, W='3/2')
        request = self.event('drain.settle', dict(audit='round-1'))
        first = submit(self.db, request)
        replay = submit(self.db, dict(request, request='replay-settle'))
        self.assertEqual(replay, first)

    def test_section_and_set_cardinality_limits(self):
        self.rain_minute_setup()
        # Five sections exceed the four-section cap before section existence is checked.
        five = self.refuse(
            'drain.audit_open', audit='wide', policy='trajectory',
            sections=['A', 'B', 'A2', 'B2', 'C'],
            sets=[{'A': 0, 'B': 0, 'A2': 0, 'B2': 0, 'C': 0}])
        self.assertEqual(five['code'], 'AUDIT_SECTION_RANGE')
        # Nine named sets exceed the eight-set cap.
        nine = self.refuse(
            'drain.audit_open', audit='many', policy='trajectory', sections=['A', 'B'],
            sets=[{'A': k, 'B': 0} for k in ('0', '1/8', '1/4', '3/8', '1/2',
                                              '5/8', '3/4', '7/8', '1')])
        self.assertEqual(nine['code'], 'AUDIT_SET_LIMIT')
        # Eight distinct sets on two sections is the accepted maximum.
        eight = self.call(
            'drain.audit_open', audit='eight', policy='trajectory', sections=['A', 'B'],
            sets=[{'A': 0, 'B': k} for k in ('0', '1/8', '1/4', '3/8', '1/2',
                                              '5/8', '3/4', '7/8')])
        self.assertTrue(eight['ok'])
        self.assertEqual(len(eight['details']['sets']), 8)

    def test_adjustments_are_named_and_never_rewrite_closed_water_postings(self):
        self.rain_minute_setup()
        self.open_round()
        self.call('drain.minute')
        before_lines = [dict(row) for row in Records(self.db, self.case).all('water')]
        self.call('drain.gauge', gauge='g', section='B', minute=2, W='3/2')
        settled = self.call('drain.settle', audit='round-1')
        after_lines = Records(self.db, self.case).all('water')
        self.assertEqual(before_lines, after_lines)
        adjustments = Records(self.db, self.case).all('audit_adjustments')
        self.assertEqual({row['fact'] for row in adjustments}, {settled['fact']})
        for row in adjustments:
            self.assertIn('ledger_W', row)
            self.assertIn('found_W', row)
        # Adjustments must not appear as rainfall or drainage of any minute.
        self.assertEqual({row['minute'] for row in after_lines}, {1, 2})

    def test_comparison_book_same_end_depth_still_invalidates_old_measurement(self):
        seed(self.db, {
            'case': 'cmp',
            'sections': [
                dict(section='S', start=0, end=10, width=10, M=0, W=1, D=0, s=1, g=1, b=0),
                dict(section='N', start=10, end=20, width=10, M=0, W=1, D=0, s=1, g=1, b=0),
            ],
            'devices': ['meter'],
            'aircraft': {'trainer': {'q': 8000, 'p': {'S': '1/2', 'N': '1/2'}}},
        })
        self.case = 'cmp'
        self.call('drain.rain', rain='r1', start=0, end=1, I=60)
        self.call('drain.minute')
        self.call('assure.calibrate', device='meter', z=0, u=1)
        measured = self.call('assure.measure', section='S', device='meter', points=POINTS)
        self.assertEqual(measured['states']['S']['state'], 'OPEN')
        self.call('drain.audit_open', audit='cmp-1', policy='trajectory',
                  sections=['S', 'N'],
                  sets=[{'S': 0, 'N': 0}, {'S': '1/2', 'N': '1/2'}])
        self.call('drain.rain', rain='dry', start=1, end=2, I=0)
        self.call('drain.minute')  # S drops 1 -> 0
        self.call('drain.rain', rain='wet', start=2, end=3, I=120)
        self.call('drain.minute')  # S returns 0 -> 1
        gauge = self.call('drain.gauge', gauge='gS', section='S', minute=3, W=1)
        self.assertEqual(gauge['details']['matched'], ['p0'])
        self.call('drain.settle', audit='cmp-1')
        state = self.state('S')
        self.assertEqual((F(state['W']), F(state['b'])), (1, 0))
        self.assertEqual(state['state'], 'NEEDS_TEST')
        self.assertFalse(state['evidence']['audit_continuity'])
        self.assertIn('WATER_CHANGED', state['reasons'])
        self.assertTrue(audit(self.db, 'cmp')['ok'])

    def test_audit_tampering_is_caught_by_replay(self):
        self.rain_minute_setup()
        self.open_round()
        self.call('drain.minute')
        self.call('drain.gauge', gauge='g', section='B', minute=2, W='3/2')
        self.call('drain.settle', audit='round-1')
        self.assertTrue(audit(self.db, self.case)['ok'])
        self.db.execute("UPDATE gauges SET data=json_set(data,'$.W','99') WHERE id='g'")
        result = audit(self.db, self.case)
        self.assertFalse(result['ok'])
        self.assertTrue(any(diff['table'] == 'gauges' for diff in result['differences']))

    def test_new_round_can_open_after_settlement_and_becomes_active(self):
        self.rain_minute_setup()
        self.open_round(audit='round-1')
        self.call('drain.minute')
        self.call('drain.gauge', gauge='g1', section='B', minute=2, W='3/2')
        self.call('drain.settle', audit='round-1')
        second = self.call('drain.audit_open', audit='round-2', policy='coverage',
                           sections=['A', 'B'],
                           sets=[{'A': 0, 'B': '1/2'}, {'A': '1/2', 'B': 0}])
        self.assertTrue(second['ok'])
        state = self.state('A')
        self.assertEqual(state['evidence']['water_audit'], 'round-2')
        self.assertEqual(state['evidence']['audit_state'], 'OPEN')
        self.assertIn('WATER_AUDIT_PENDING', state['reasons'])
        store = Records(self.db, self.case)
        self.assertEqual([row['id'] for row in store.all('audits')], ['round-1', 'round-2'])
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_cli_audit_round_show_and_audit(self):
        def cli(*args, code=0):
            process = subprocess.run(
                [sys.executable or str(Path(sysconfig.get_config_var('BINDIR')) / 'python3'),
                 '-B', '-m', 'touchdown_ledger', '--db', str(self.path), *args],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False)
            self.assertEqual(process.returncode, code, process.stdout + process.stderr)
            return json.loads(process.stdout)

        self.rain_minute_setup()
        self.open_round()
        self.call('drain.minute')
        request = self.event('drain.gauge', dict(gauge='g-b', section='B', minute=2, W='3/2'))
        path = self.path.parent / 'gauge.json'
        path.write_text(json.dumps(request), encoding='utf-8')
        cli('drain', 'gauge', '--file', str(path))
        settle_request = self.event('drain.settle', dict(audit='round-1'))
        path.write_text(json.dumps(settle_request), encoding='utf-8')
        receipt = cli('drain', 'settle', '--file', str(path))
        self.assertEqual(receipt['details']['state'], 'SETTLED')
        ledger = cli('drain', 'show', '--case', self.case)['ledger']
        self.assertEqual(len(ledger['audits']), 1)
        self.assertEqual(len(ledger['gauges']), 1)
        self.assertEqual(len(ledger['audit_adjustments']), 2)
        self.assertTrue(cli('audit', '--case', self.case)['ok'])


if __name__ == '__main__':
    unittest.main()
