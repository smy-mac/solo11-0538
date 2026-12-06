"""Duplicate-shift review: surviving overposting, settlement and qualification."""
from contextlib import closing
from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import sysconfig
import unittest

from touchdown_ledger.__main__ import read_json
from touchdown_ledger.audit import audit
from touchdown_ledger.demo import FIXTURES, run
from touchdown_ledger.inputs import Rejected
from touchdown_ledger.service import seed, show, submit
from touchdown_ledger.store import Records, connect, initialize


def points(r, v=40, T=20):
    return {'A': dict(r=r, v=v, T=T), 'B': dict(r=r, v=v, T=T)}


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / 'ledger.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.case = 'dup-drill'
        self.counter = 0
        self.seed_review_case()

    def seed_review_case(self, *, groove_b=0, W=0, case=None):
        if case is not None:
            self.case = case
        cfg = {
            'case': self.case,
            'sections': [
                dict(section='S', start=0, end=10, width=10, M=0, W=W, D=0, s=1, g=1, b=groove_b),
                dict(section='T', start=10, end=20, width=10, M=0, W=W, D=0, s=1, g=1, b=groove_b),
            ],
            'devices': ['meter'],
            'aircraft': {
                # X posts (4000, 2000); Y posts (4000, 4000)
                'acX': dict(q=6000, p={'S': '2/3', 'T': '1/3'}),
                'acY': dict(q=8000, p={'S': '1/2', 'T': '1/2'}),
            },
        }
        seed(self.db, cfg)

    def event(self, action, payload, minute=None):
        self.counter += 1
        current = show(self.db, self.case)
        key = f'e{self.counter}'
        return dict(case=self.case, request=key, fact=key, action=action, payload=payload,
                    version=current['version'],
                    minute=current['minute']+int(action == 'drain.minute')
                    if minute is None else minute)

    def call(self, action, **payload):
        return submit(self.db, self.event(action, payload))

    def section(self, name):
        snap = show(self.db, self.case)
        return next(s for s in snap['sections'] if s['section'] == name)

    def state(self, name):
        s = self.section(name)
        return s['state'], s['reasons']

    def prepare_landings_and_s_work(self):
        self.call('deposit.landing', aircraft='acX', shift='X', n=1)
        self.call('deposit.landing', aircraft='acY', shift='Y', n=1)
        self.call('assure.close', section='S', work='wS')
        strip = self.call('assure.strip', work='wS', a=50, method='gentle')
        self.assertEqual((strip['details']['removed_g'], strip['details']['after_g'],
                          strip['details']['after_D']), ('4000', '4000', '1/2'))
        self.call('assure.finish', work='wS')

    def open_review(self):
        return self.call('deposit.review', review='rev-1', first='X', second='Y')

    def do_t_work(self):
        self.call('assure.close', section='T', work='wT')
        strip = self.call('assure.strip', work='wT', a=50, method='gentle')
        self.assertEqual((strip['details']['removed_g'], strip['details']['after_g']),
                         ('3000', '3000'))
        self.call('assure.finish', work='wT')
        return strip

    def test_demo_fixture_reproduces_the_whole_drill(self):
        result, steps, store = self._demo()
        self.assertTrue(result['ok'])
        views = {v['shift']: {l['section']: l for l in v['lines']}
                 for v in steps['open-review']['details']['opened_views']}
        self.assertEqual((views['X']['S']['residual_g'], views['X']['T']['residual_g']),
                         ('2000', '2000'))
        self.assertEqual((views['Y']['S']['residual_g'], views['Y']['T']['residual_g']),
                         ('2000', '4000'))
        measure = steps['measure-t-all-interpretations']['details']
        self.assertEqual((measure['P'], measure['X']), ('5/8', '7/10'))
        self.assertFalse(measure['passed'])
        self.assertTrue(measure['review_passed'])
        self.assertEqual([(i['shift'], i['residual_g'], i['effective_M'], i['P'])
                          for i in measure['interpretations']],
                         [('X', '1000', '2000', '27/40'), ('Y', '2000', '1000', '29/40')])
        adjustments = steps['confirm-y-duplicate']['details']['adjustments']
        self.assertEqual([(a['section'], a['posted_g'], a['removed_g'], a['adjustment_g'],
                           a['before_g'], a['after_g']) for a in adjustments],
                         [('S', '4000', '2000', '-2000', '4000', '2000'),
                          ('T', '4000', '2000', '-2000', '3000', '1000')])
        final = {s['section']: s for s in result['final']['sections']}
        self.assertEqual((final['S']['M'], final['T']['M']), ('2000', '1000'))
        self.assertEqual((final['S']['D'], final['T']['D']), ('1/2', '1/2'))
        self.assertEqual(final['T']['state'], 'OPEN')
        # The original strip receipt still records the real 3000 g removal.
        self.assertEqual([s['removed_g'] for s in store.all('strips')
                          if s['section'] == 'T'], ['3000'])

    def _demo(self):
        result = run(self.path, 'duplicate-review', scenario_loader=read_json)
        steps = {s['step']: s['result'] for s in result['steps']}
        return result, steps, Records(self.db, 'duplicate-review')

    def test_live_candidate_residuals_follow_real_work_while_review_open(self):
        self.prepare_landings_and_s_work()
        opened = self.open_review()['details']
        residual = {v['shift']: {l['section']: F(l['residual_g']) for l in v['lines']}
                    for v in opened['opened_views']}
        self.assertEqual(residual['X'], {'S': F(2000), 'T': F(2000)})
        self.assertEqual(residual['Y'], {'S': F(2000), 'T': F(4000)})
        # Official glue account stays untouched while the review is pending.
        self.assertEqual((self.section('S')['M'], self.section('T')['M']), ('4000', '6000'))
        self.do_t_work()
        snap = show(self.db, self.case)
        self.assertEqual(self.section('T')['M'], '3000')
        live = {v['shift']: {l['section']: F(l['residual_g']) for l in v['lines']}
                for v in snap['review']['views']}
        self.assertEqual(live['X']['T'], F(1000))
        self.assertEqual(live['Y']['T'], F(2000))
        self.assertEqual(live['X']['S'], F(2000))
        self.assertEqual(live['Y']['S'], F(2000))
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_settlement_writes_off_only_surviving_glue_and_keeps_history(self):
        self.prepare_landings_and_s_work()
        self.open_review()
        self.do_t_work()
        before_snap = show(self.db, self.case)
        result = self.call('deposit.confirm', review='rev-1', duplicate='Y', evidence='ev-y')
        for line in result['details']['adjustments']:
            self.assertEqual(F(line['posted_g']),
                             F(line['removed_g']) - F(line['adjustment_g']))
        self.assertEqual((self.section('S')['M'], self.section('T')['M']), ('2000', '1000'))
        self.assertEqual((self.section('S')['D'], self.section('T')['D']), ('1/2', '1/2'))
        store = Records(self.db, self.case)
        # Old landings, deposits, orders, strip receipts and snapshots survive unchanged.
        self.assertEqual({l['input']['shift'] for l in store.all('landings')}, {'X', 'Y'})
        self.assertEqual([s['removed_g'] for s in store.all('strips')
                          if s['section'] == 'T'], ['3000'])
        historical = show(self.db, self.case, at=(before_snap['minute'], before_snap['seq']))
        self.assertEqual(next(s for s in historical['sections'] if s['section'] == 'T')['M'], '3000')
        review = store.get('reviews', 'rev-1')
        self.assertEqual((review['state'], review['duplicate'], review['evidence']),
                         ('RESOLVED', 'Y', 'ev-y'))
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_pending_measurement_official_account_fails_but_all_interpretations_open(self):
        self.prepare_landings_and_s_work()
        self.open_review()
        self.do_t_work()
        self.call('assure.calibrate', device='meter', z=0, u=1)
        response = self.call('assure.measure', section='T', device='meter', points=points('7/8'))
        details = response['details']
        self.assertEqual((details['P'], details['X'], details['passed']),
                         ('5/8', '7/10', False))
        self.assertTrue(details['review_passed'])
        self.assertEqual(self.state('T'), ('OPEN', []))
        # Settling on Y (one of the already verified interpretations) keeps the opening.
        self.call('deposit.confirm', review='rev-1', duplicate='Y', evidence='ev-y')
        self.assertEqual(self.state('T'), ('OPEN', []))
        self.assertEqual(self.section('T')['evidence']['review_state'], 'RESOLVED')

    def test_one_failing_interpretation_blocks_opening_under_both_policies(self):
        self.prepare_landings_and_s_work()
        self.open_review()
        self.do_t_work()
        self.call('assure.calibrate', device='meter', z=0, u=1)
        response = self.call('assure.measure', section='T', device='meter',
                             points=points('13/16'))
        details = response['details']
        # On the official account the deviation passes; the Y interpretation fails.
        self.assertTrue(details['passed'])
        self.assertFalse(details['review_passed'])
        verdict = {i['shift']: i for i in details['interpretations']}
        self.assertTrue(verdict['X']['passed'])
        self.assertEqual(verdict['Y']['reasons'], ['MODEL_DISAGREEMENT'])
        state, reasons = self.state('T')
        self.assertEqual(state, 'BLOCKED')
        self.assertIn('Y:MODEL_DISAGREEMENT', reasons)
        # Confirming Y cannot turn the failed evidence into an opening.
        self.call('deposit.confirm', review='rev-1', duplicate='Y', evidence='ev-y')
        self.assertEqual(self.state('T')[0], 'BLOCKED')

    def test_water_generation_change_voids_signed_off_opening_even_after_confirmation(self):
        self.seed_review_case(groove_b=1, case='water-drill')  # blocked groove retains light rain
        self.prepare_landings_and_s_work()
        self.open_review()
        self.do_t_work()
        self.call('assure.calibrate', device='meter', z=0, u=1)
        self.call('assure.measure', section='T', device='meter', points=points('7/8'))
        self.assertEqual(self.state('T'), ('OPEN', []))
        self.call('drain.rain', rain='wet', start=0, end=3, I=30)
        self.call('drain.minute')
        self.assertEqual(self.state('T'), ('NEEDS_TEST', ['WATER_CHANGED']))
        self.call('deposit.confirm', review='rev-1', duplicate='Y', evidence='ev-y')
        # The old measurement cannot be revived by the settlement.
        self.assertEqual(self.state('T'), ('NEEDS_TEST', ['WATER_CHANGED']))
        # A fresh retest on the final glue account opens normally; the model
        # value at the wet surface (W=1/2, M=1000, D=1/2) is exactly 27/40, and
        # the corrected reading applies the 4/5 gain (r=27/32 -> X=27/40).
        self.call('assure.measure', section='T', device='meter',
                  points=points('27/32'))
        self.assertEqual(self.state('T'), ('OPEN', []))

    def test_review_rejections_and_settled_shift_guard(self):
        self.prepare_landings_and_s_work()
        self.assertEqual(self.call('deposit.review', review='r', first='X', second='X')['code'],
                         'REVIEW_SAME_SHIFT')
        self.assertEqual(self.call('deposit.review', review='r', first='X', second='NOPE')['code'],
                         'UNKNOWN_SHIFT')
        self.open_review()
        self.assertEqual(self.call('deposit.review', review='r2', first='X', second='Y')['code'],
                         'REVIEW_OPEN_EXISTS')
        self.assertEqual(self.call('deposit.confirm', review='rev-1', duplicate='Z',
                                   evidence='e')['code'], 'REVIEW_CANDIDATE')
        self.assertEqual(self.call('deposit.confirm', review='missing', duplicate='X',
                                   evidence='e')['code'], 'UNKNOWN_REVIEW')
        self.call('deposit.confirm', review='rev-1', duplicate='Y', evidence='ev-y')
        self.assertEqual(self.call('deposit.review', review='r3', first='X', second='Y')['code'],
                         'DUPLICATE_SETTLED')
        self.assertEqual(self.call('deposit.confirm', review='rev-1', duplicate='Y',
                                   evidence='ev-y')['code'], 'REVIEW_NOT_OPEN')

    def test_ordinary_landings_water_and_work_continue_while_review_pending(self):
        self.prepare_landings_and_s_work()
        self.open_review()
        extra = self.call('deposit.landing', aircraft='acX', shift='Z', n=1)
        self.assertTrue(extra['ok'])
        # S held 4000 g; acX posts 6000 * 2/3 = 4000 g more onto S.
        self.assertEqual(self.section('S')['M'], '8000')
        # An active work order still dominates the qualification.
        self.call('assure.close', section='T', work='wT')
        self.assertEqual(self.state('T'), ('WORK_CLOSED', ['WORK_ACTIVE']))
        self.call('assure.strip', work='wT', a=50, method='gentle')
        self.call('assure.finish', work='wT')
        # A/B retests on an undisputed, measurement-free section follow the normal rule.
        self.call('assure.calibrate', device='meter', z=0, u=1)
        self.assertEqual(self.state('S')[0], 'NEEDS_TEST')

    def test_reopen_resend_of_accepted_confirmation_returns_original_receipt(self):
        self.prepare_landings_and_s_work()
        self.open_review()
        self.do_t_work()
        request = self.event('deposit.confirm',
                             dict(review='rev-1', duplicate='Y', evidence='ev-y'))
        accepted = submit(self.db, request)
        with closing(connect(self.path)) as reopened:
            replay = submit(reopened, dict(request, request='transport-retry'))
            self.assertEqual(replay, accepted)
            self.assertTrue(audit(reopened, self.case)['ok'])

    def test_same_minute_strip_before_landing_is_not_charged_to_that_landing(self):
        order_db = self.directory / 'order.db'
        self.db.close()
        self.db = connect(order_db)
        initialize(self.db)
        self.case = 'order-drill'
        self.counter = 0
        cfg = {
            'case': self.case,
            'sections': [
                dict(section='S', start=0, end=10, width=10, M=8000, W=0, D=0, s=1, g=1, b=0),
                dict(section='T', start=10, end=20, width=10, M=0, W=0, D=0, s=1, g=1, b=0),
            ],
            'devices': ['meter'],
            'aircraft': {'ac': dict(q=4000, p={'S': 1, 'T': 0})},
        }
        seed(self.db, cfg)
        self.call('assure.close', section='S', work='w')
        self.assertEqual(self.call('assure.strip', work='w', a=50,
                                   method='gentle')['details']['removed_g'], '4000')
        self.call('assure.finish', work='w')
        self.call('deposit.landing', aircraft='ac', shift='L', n=1)
        self.call('deposit.landing', aircraft='ac', shift='M', n=1)
        review = self.call('deposit.review', review='rev', first='L', second='M')['details']
        for view in review['opened_views']:
            line, = (line for line in view['lines'] if line['section'] == 'S')
            self.assertEqual(line['residual_g'], '4000')
            self.assertEqual(line['strip_facts'], [])
        result = self.call('deposit.confirm', review='rev', duplicate='L', evidence='e')
        adjustment, = (a for a in result['details']['adjustments'] if a['section'] == 'S')
        self.assertEqual((adjustment['posted_g'], adjustment['removed_g'],
                          adjustment['adjustment_g']), ('4000', '0', '-4000'))
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_cli_review_confirm_show_and_audit(self):
        python = sys.executable or str(Path(sysconfig.get_config_var('BINDIR')) / 'python3')

        def cli(*args, code=0):
            process = subprocess.run([python, '-B', '-m', 'touchdown_ledger', '--db', str(self.path),
                                      *args], cwd=Path(__file__).resolve().parents[1],
                                     capture_output=True, text=True, check=False)
            self.assertEqual(process.returncode, code, process.stdout + process.stderr)
            return json.loads(process.stdout)

        self.prepare_landings_and_s_work()
        self.open_review()
        self.do_t_work()
        self.call('assure.calibrate', device='meter', z=0, u=1)
        self.call('assure.measure', section='T', device='meter', points=points('7/8'))
        request = self.event('deposit.confirm',
                             dict(review='rev-1', duplicate='Y', evidence='ev-y'))
        path = self.directory / 'confirm.json'
        path.write_text(json.dumps(request), encoding='utf-8')
        receipt = cli('deposit', 'confirm', '--file', str(path))
        self.assertEqual(receipt['details']['duplicate'], 'Y')
        ledger = cli('deposit', 'show', '--case', self.case)['ledger']
        self.assertEqual({a['section']: a['adjustment_g'] for a in ledger['adjustments']},
                         {'S': '-2000', 'T': '-2000'})
        self.assertTrue(cli('audit', '--case', self.case)['ok'])
        # Tampering is detected by the event-rebuild audit.
        self.db.execute("UPDATE adjustments SET data=json_set(data,'$.adjustment_g','-1')")
        self.assertEqual(cli('audit', '--case', self.case, code=3)['code'], 'AUDIT_DIFFERENCE')


if __name__ == '__main__':
    unittest.main()
