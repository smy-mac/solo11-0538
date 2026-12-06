"""Calibration recall review: ranges, draft answers, handover impact and replay."""
from contextlib import closing
from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import sysconfig
import unittest

from touchdown_ledger import recall
from touchdown_ledger.audit import audit
from touchdown_ledger.demo import run
from touchdown_ledger.__main__ import read_json
from touchdown_ledger.service import seed, show, submit
from touchdown_ledger.store import Records, connect, initialize


ROOT = Path(__file__).resolve().parents[1]


def points(r, v=40, T=20):
    return {'A': dict(r=r, v=v, T=T), 'B': dict(r=r, v=v, T=T)}


def section(snapshot, name):
    return next(s for s in snapshot['sections'] if s['section'] == name)


def runway(case):
    """A is 300 m with model 3/5; B and C are 100 m with model 4/5."""
    return dict(case=case, devices=['meter'],
                sections=[dict(section='A', start=0, end=300, width=10, M=120000,
                               W=0, D=0, s=1, g=1, b=0),
                          dict(section='B', start=300, end=400, width=10, M=0,
                               W=0, D=0, s=1, g=1, b=0),
                          dict(section='C', start=400, end=500, width=10, M=0,
                               W=0, D=0, s=1, g=1, b=0)],
                aircraft={'trainer': dict(q=8000, p=dict(A='1/3', B='1/3', C='1/3'))})


# s = 3a/4 + b over [1/2, 3/5], t = a + b over [7/10, 4/5], independently.
RANGE = [dict(a='3/4', b=1, sense='>=', bound='1/2'),
         dict(a='3/4', b=1, sense='<=', bound='3/5'),
         dict(a=1, b=1, sense='>=', bound='7/10'),
         dict(a=1, b=1, sense='<=', bound='4/5')]
DRAFTS = {'s-line': dict(a='3/4', b=1, bound='11/20'),
          't-line': dict(a=1, b=1, bound='3/4')}


def constraints_of(entry):
    return recall.current_constraints(entry)


def holds(entry, a, b):
    for alpha, beta, gamma, strict in recall.current_constraints(entry):
        value = alpha*a + beta*b
        if strict and not value > gamma:
            return False
        if not strict and not value >= gamma:
            return False
    return True


class RecallTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / 'ledger.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.case = 'recall-review'
        self.counter = 0

    def initial(self, cfg=None):
        cfg = cfg or runway(self.case)
        seed(self.db, cfg)
        return cfg

    def event(self, action, **payload):
        self.counter += 1
        current = show(self.db, self.case)
        key = f'e{self.counter}'
        return dict(case=self.case, request=key, fact=key, action=action, payload=payload,
                    version=current['version'],
                    minute=current['minute']+int(action == 'drain.minute'))

    def call(self, action, **payload):
        return submit(self.db, self.event(action, **payload))

    def calibrate_and_measure(self):
        self.call('assure.calibrate', device='meter', z=0, u=1)
        self.call('assure.measure', section='A', device='meter', points=points('3/4'))
        self.call('assure.measure', section='B', device='meter', points=points(1))
        self.call('assure.measure', section='C', device='meter', points=points(1))

    def issue(self, constraints=RANGE, drafts=DRAFTS, calibration=None):
        if calibration is None:
            calibration = self.calibration
        return self.call('recall.issue', calibration=calibration,
                         constraints=constraints, drafts=drafts)

    def test_recall_answer_rain_close_and_replay(self):
        self.initial()
        self.calibrate_and_measure()
        self.calibration = self.db.execute(
            "SELECT id FROM calibrations WHERE case_id=?", (self.case,)).fetchone()['id']
        handover = self.call('assure.handover')
        self.assertEqual(handover['details']['available'], ['A', 'B', 'C'])
        at = (handover['minute'], handover['seq'])

        issued = self.issue()
        self.assertTrue(issued['ok'])
        for name in ('A', 'B', 'C'):
            self.assertEqual(issued['states'][name]['state'], 'NEEDS_TEST')
            self.assertEqual(issued['states'][name]['reasons'], ['RECALL_UNCERTAIN'])
        current = show(self.db, self.case)
        self.assertEqual(current['needs_test'], ['A', 'B', 'C'])

        # The old handover is rejudged jointly: each section is uncertain, and
        # one shared parameter pair can fail all three at once.
        old = show(self.db, self.case, at=at)
        self.assertEqual(old['available'], ['A', 'B', 'C'])
        analysis, = old['recalls']
        self.assertEqual(analysis['recall'], issued['fact'])
        self.assertEqual({k: v['verdict'] for k, v in analysis['sections'].items()},
                         {'A': 'uncertain', 'B': 'uncertain', 'C': 'uncertain'})
        peak = analysis['max_failures']
        self.assertEqual(peak['count'], 3)
        self.assertEqual(peak['sections'], ['A', 'B', 'C'])
        a0, b0 = F(peak['parameters']['a']), F(peak['parameters']['b'])
        entry = Records(self.db, self.case).get('recalls', issued['fact'])
        self.assertTrue(holds(entry, a0, b0))

        # Default recommendation resolves the longest complete section first.
        minute = current['minute']
        store = Records(self.db, self.case)
        longest, = recall.recommend(store, minute)
        self.assertEqual(longest['recommendation']['draft'], 's-line')
        self.assertEqual(longest['recommendation']['branches'],
                         {'satisfied': {'A': 'open'}, 'unsatisfied': {'A': 'blocked'}})
        count, = recall.recommend(store, minute, policy='count')
        self.assertEqual(count['recommendation']['draft'], 't-line')
        self.assertEqual(sorted(count['recommendation']['guaranteed']), ['B', 'C'])
        analysis = longest['analysis']
        self.assertEqual(analysis['s-line']['branches'],
                         {'satisfied': {'A': 'open'}, 'unsatisfied': {'A': 'blocked'}})
        self.assertEqual(analysis['t-line']['branches'],
                         {'satisfied': {'B': 'open', 'C': 'open'},
                          'unsatisfied': {'B': 'blocked', 'C': 'blocked'}})

        # The instrument truly satisfies s = 29/50 >= 11/20: A reopens at once.
        req = self.event('recall.answer', recall=issued['fact'], draft='s-line',
                         satisfied=True)
        answer = submit(self.db, req)
        self.assertTrue(answer['ok'])
        self.assertEqual(answer['states']['A']['state'], 'OPEN')
        for name in ('B', 'C'):
            self.assertEqual(answer['states'][name]['reasons'], ['RECALL_UNCERTAIN'])
        current = show(self.db, self.case)
        self.assertEqual(current['available'], ['A'])
        self.assertEqual(current['needs_test'], ['B', 'C'])

        # Resending the accepted answer replays the original receipt, whether by
        # request id or by fact id; any other answer attempt is refused because
        # the retrieval is spent.
        self.assertEqual(submit(self.db, req), answer)
        self.assertEqual(submit(self.db, dict(req, request='replay', version=999)), answer)
        closed = self.call('recall.answer', recall=issued['fact'], draft='t-line',
                           satisfied=True)
        self.assertEqual(closed['code'], 'RECALL_CLOSED')

        # The recalled calibration no longer accepts new measurements.
        paused = self.call('assure.measure', section='A', device='meter', points=points('3/4'))
        self.assertEqual(paused['code'], 'CALIBRATION_RECALLED')

        # Under the narrowed range the old handover now proves A qualified;
        # B and C can still fail together, but no more than two can.
        old = show(self.db, self.case, at=at)
        self.assertEqual(old['available'], ['A', 'B', 'C'])
        analysis, = old['recalls']
        self.assertEqual({k: v['verdict'] for k, v in analysis['sections'].items()},
                         {'A': 'qualified', 'B': 'uncertain', 'C': 'uncertain'})
        peak = analysis['max_failures']
        self.assertEqual((peak['count'], peak['sections']), (2, ['B', 'C']))
        self.assertTrue(holds(Records(self.db, self.case).get('recalls', issued['fact']),
                              F(peak['parameters']['a']), F(peak['parameters']['b'])))

        # First positive-rain minute: everything drains, depth stays 0 mm, yet
        # the water evidence generation advances and A must be retested.
        self.call('drain.rain', rain='wet', start=current['minute'],
                  end=current['minute']+1, I=60)
        before = section(show(self.db, self.case), 'A')['water_gen']
        minute1 = self.call('drain.minute')
        line, = [p for p in minute1['details']['postings'] if p['section'] == 'A']
        self.assertEqual((line['after_mm'], line['in_mm'], line['out_mm']), ('0', '1', '1'))
        self.assertEqual(section(show(self.db, self.case), 'A')['water_gen'], before+1)
        self.assertEqual(minute1['states']['A']['reasons'], ['WATER_CHANGED'])
        new_handover = self.call('assure.handover')
        self.assertEqual(new_handover['details']['available'], [])
        self.assertEqual(new_handover['details']['needs_test'], ['A', 'B', 'C'])

        # The receipt that restored A and the pre-rain handover stay queryable.
        self.assertEqual(show(self.db, self.case, request=req['request'])['receipt'], answer)
        restored = show(self.db, self.case, at=(answer['minute'], answer['seq']))
        self.assertEqual(restored['available'], ['A'])
        self.assertEqual(show(self.db, self.case, at=at)['available'], ['A', 'B', 'C'])

        # A fresh calibration restores the normal measurement flow.
        self.call('assure.calibrate', device='meter', z=0, u=1)
        for name, r in (('A', '3/4'), ('B', 1), ('C', 1)):
            self.call('assure.measure', section=name, device='meter', points=points(r))
        self.assertEqual(show(self.db, self.case)['available'], ['A', 'B', 'C'])

        # Recall and answer replay exactly from the accepted events.
        self.assertTrue(audit(self.db, self.case)['ok'])
        with closing(connect(self.path)) as reopened:
            self.assertTrue(audit(reopened, self.case)['ok'])
            self.assertEqual(show(reopened, self.case, at=at)['recalls'], [analysis])

    def test_count_policy_restores_most_sections(self):
        self.case = 'recall-by-count'
        self.initial()
        self.calibrate_and_measure()
        self.calibration = self.db.execute(
            "SELECT id FROM calibrations WHERE case_id=?", (self.case,)).fetchone()['id']
        self.call('assure.handover')
        issued = self.issue()
        store = Records(self.db, self.case)
        recommendation, = recall.recommend(store, 0, policy='count')
        self.assertEqual(recommendation['recommendation']['draft'], 't-line')
        # The instrument truly satisfies t = 39/50 >= 3/4: B and C reopen.
        answer = self.call('recall.answer', recall=issued['fact'], draft='t-line',
                           satisfied=True)
        self.assertEqual(answer['states']['B']['state'], 'OPEN')
        self.assertEqual(answer['states']['C']['state'], 'OPEN')
        self.assertEqual(answer['states']['A']['reasons'], ['RECALL_UNCERTAIN'])
        current = show(self.db, self.case)
        self.assertEqual(current['available'], ['B', 'C'])
        self.assertEqual(current['needs_test'], ['A'])
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_joint_impact_is_not_a_per_section_merge(self):
        self.case = 'recall-joint'
        self.initial(dict(case=self.case, devices=['meter'],
                          sections=[dict(section='S1', start=0, end=10, width=10, M=5000,
                                         W=0, D=0, s=1, g=1, b=0),
                                    dict(section='S2', start=10, end=20, width=10, M=3000,
                                         W=0, D=0, s=1, g=1, b=0)],
                          aircraft={'trainer': dict(q=8000, p=dict(S1='1/2', S2='1/2'))}))
        self.call('assure.calibrate', device='meter', z=0, u=1)
        self.call('assure.measure', section='S1', device='meter', points=points('3/4'))
        self.call('assure.measure', section='S2', device='meter', points=points('3/4'))
        handover = self.call('assure.handover')
        self.assertEqual(handover['details']['available'], ['S1', 'S2'])
        self.calibration = self.db.execute(
            "SELECT id FROM calibrations WHERE case_id=?", (self.case,)).fetchone()['id']
        constraints = [dict(a='3/4', b=1, sense='>=', bound='11/20'),
                       dict(a='3/4', b=1, sense='<=', bound='13/20'),
                       dict(a=1, b=0, sense='>=', bound='1/2'),
                       dict(a=1, b=0, sense='<=', bound=1)]
        issued = self.issue(constraints=constraints, drafts={})
        self.assertTrue(issued['ok'])
        old = show(self.db, self.case, at=(handover['minute'], handover['seq']))
        analysis, = old['recalls']
        # Each section can be wrong on its own, yet never both at once.
        self.assertEqual({k: v['verdict'] for k, v in analysis['sections'].items()},
                         {'S1': 'uncertain', 'S2': 'uncertain'})
        peak = analysis['max_failures']
        self.assertEqual(peak['count'], 1)
        self.assertEqual(len(peak['sections']), 1)
        entry = Records(self.db, self.case).get('recalls', issued['fact'])
        a0, b0 = F(peak['parameters']['a']), F(peak['parameters']['b'])
        self.assertTrue(holds(entry, a0, b0))
        measurements = {s['section']: Records(self.db, self.case).get('measurements',
                        s['evidence']['measurement']) for s in old['sections']}
        failing = [k for k, m in measurements.items() if recall._fails_at(m, (a0, b0))]
        self.assertEqual(sorted(failing), peak['sections'])
        # At exactly 3/5 both sections pass.
        self.assertFalse(any(recall._fails_at(m, (F(4, 5), 0))
                             for m in measurements.values()))
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_contradictory_answer_is_not_booked_and_costs_nothing(self):
        self.initial()
        self.calibrate_and_measure()
        self.calibration = self.db.execute(
            "SELECT id FROM calibrations WHERE case_id=?", (self.case,)).fetchone()['id']
        # The range already keeps s >= 1/2, so "not satisfied" is impossible.
        issued = self.issue(drafts={'floor': dict(a='3/4', b=1, bound='1/2')})
        report, = recall.recommend(Records(self.db, self.case), 0)
        # The impossible branch is omitted; the possible one rules nothing out.
        self.assertEqual(list(report['analysis']['floor']['branches']), ['satisfied'])
        self.assertIsNone(report['recommendation'])
        version = show(self.db, self.case)['version']
        refused = self.call('recall.answer', recall=issued['fact'], draft='floor',
                            satisfied=False)
        self.assertEqual(refused['code'], 'RECALL_ANSWER_CONTRADICTS')
        self.assertEqual(show(self.db, self.case)['version'], version)
        entry = Records(self.db, self.case).get('recalls', issued['fact'])
        self.assertFalse(entry['closed'])
        accepted = self.call('recall.answer', recall=issued['fact'], draft='floor',
                             satisfied=True)
        self.assertTrue(accepted['ok'])
        entry = Records(self.db, self.case).get('recalls', issued['fact'])
        self.assertTrue(entry['closed'])
        # The booked answer narrows nothing, so the sections stay undecided.
        self.assertEqual(show(self.db, self.case)['needs_test'], ['A', 'B', 'C'])
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_range_and_target_validation(self):
        self.initial()
        self.calibrate_and_measure()
        self.calibration = self.db.execute(
            "SELECT id FROM calibrations WHERE case_id=?", (self.case,)).fetchone()['id']
        empty = [dict(a='3/4', b=1, sense='>=', bound='3/5'),
                 dict(a='3/4', b=1, sense='<', bound='3/5')]
        self.assertEqual(self.issue(constraints=empty)['code'], 'RECALL_RANGE_EMPTY')
        unbounded = [dict(a='3/4', b=1, sense='>=', bound='1/2'),
                     dict(a=1, b=0, sense='>=', bound='1/2')]
        self.assertEqual(self.issue(constraints=unbounded)['code'], 'RECALL_RANGE_UNBOUNDED')
        sign = [dict(a=1, b=0, sense='>=', bound=0), dict(a=1, b=0, sense='<=', bound=1),
                dict(a=0, b=1, sense='>=', bound=0), dict(a=0, b=1, sense='<=', bound=1)]
        self.assertEqual(self.issue(constraints=sign)['code'], 'RECALL_RANGE_A_POSITIVE')
        self.assertEqual(self.issue(calibration='missing')['code'], 'UNKNOWN_CALIBRATION')
        self.assertEqual(self.call('recall.answer', recall='missing', draft='s-line',
                                   satisfied=True)['code'], 'UNKNOWN_RECALL')
        self.assertEqual(show(self.db, self.case)['available'], ['A', 'B', 'C'])
        issued = self.issue()
        self.assertTrue(issued['ok'])
        self.assertEqual(self.issue()['code'], 'RECALL_EXISTS')
        self.assertEqual(self.call('recall.answer', recall=issued['fact'], draft='none',
                                   satisfied=True)['code'], 'UNKNOWN_DRAFT')

    def test_recall_attribution_and_same_minute_order(self):
        self.initial()
        self.call('assure.calibrate', device='meter', z=0, u=1)
        first = self.db.execute("SELECT id FROM calibrations WHERE case_id=?",
                                (self.case,)).fetchone()['id']
        self.call('assure.measure', section='A', device='meter', points=points('3/4'))
        handover = self.call('assure.handover')
        self.assertEqual(handover['details']['available'], ['A'])
        # Same minute, later sequence: a second measurement becomes the evidence.
        self.call('assure.measure', section='A', device='meter', points=points(1))
        issued = self.issue(calibration=first)
        self.assertTrue(issued['ok'])
        current = show(self.db, self.case)
        # A's latest reading shares t = a+b in [7/10, 4/5], always too high.
        self.assertEqual(section(current, 'A')['state'], 'BLOCKED')
        self.assertEqual(section(current, 'A')['reasons'], ['RECALL_FAILED'])
        # The frozen handover still points at the first measurement (r = 3/4),
        # which the current range can no longer prove either way.
        old = show(self.db, self.case, at=(handover['minute'], handover['seq']))
        analysis, = old['recalls']
        self.assertEqual(analysis['sections']['A']['verdict'], 'uncertain')
        self.assertNotIn('B', analysis['sections'])
        # A later calibration of the same device is a different fact: sections
        # measured under it are untouched by this recall.
        self.call('assure.calibrate', device='meter', z=0, u=1)
        second = self.db.execute("SELECT id FROM calibrations WHERE case_id=? ORDER BY id",
                                 (self.case,)).fetchall()[1]['id']
        self.call('assure.measure', section='B', device='meter', points=points(1))
        current = show(self.db, self.case)
        self.assertEqual(section(current, 'B')['state'], 'OPEN')
        self.assertEqual(section(current, 'A')['state'], 'NEEDS_TEST')
        self.assertEqual(section(current, 'A')['reasons'], ['CALIBRATION_REPLACED'])
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_unrecalled_ledger_transacts_as_usual(self):
        result = run(self.path, 'joint-drain-expiry', scenario_loader=read_json)
        self.assertTrue(result['ok'])
        old = show(self.db, result['case'], at=(0, 1))
        self.assertNotIn('recalls', old)
        domain = show(self.db, result['case'], domain='recall')
        self.assertEqual(domain['ledger']['recalls'], [])
        self.assertEqual(domain['recommendations'], [])

    def test_pre_recall_ledger_file_is_migrated_in_place(self):
        result = run(self.path, 'joint-landing-rain', scenario_loader=read_json)
        self.assertTrue(result['ok'])
        # Simulate a ledger file booked before recalls existed.
        self.db.execute('DROP TABLE recalls')
        self.assertEqual(initialize(self.db)['schema_version'], 1)
        with closing(connect(self.path)) as reopened:
            self.assertEqual(show(reopened, result['case'])['available'], ['S'])
            self.assertTrue(audit(reopened, result['case'])['ok'])

    def test_cli_recall_flow(self):
        self.initial()
        self.calibrate_and_measure()
        self.calibration = self.db.execute(
            "SELECT id FROM calibrations WHERE case_id=?", (self.case,)).fetchone()['id']
        handover = self.call('assure.handover')

        def cli(*args, code=0):
            process = subprocess.run(
                [sys.executable or str(Path(sysconfig.get_config_var('BINDIR')) / 'python3'),
                 '-B', '-m', 'touchdown_ledger', '--db', str(self.path), *args],
                cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertEqual(process.returncode, code, process.stdout + process.stderr)
            return json.loads(process.stdout)

        data = self.directory / 'issue.json'
        data.write_text(json.dumps(self.event('recall.issue', calibration=self.calibration,
                                              constraints=RANGE, drafts=DRAFTS)),
                        encoding='utf-8')
        issued = cli('recall', 'issue', '--file', str(data))
        self.assertTrue(issued['ok'])
        listed = cli('recall', 'show', '--case', self.case)
        recommendation, = listed['recommendations']
        self.assertEqual(recommendation['recommendation']['draft'], 's-line')
        data.write_text(json.dumps(self.event('recall.answer', recall=issued['fact'],
                                              draft='s-line', satisfied=True)),
                        encoding='utf-8')
        answer = cli('recall', 'answer', '--file', str(data))
        self.assertEqual(answer['states']['A']['state'], 'OPEN')
        old = cli('show', '--case', self.case, '--at',
                  f"{handover['minute']},{handover['seq']}")
        self.assertEqual(old['available'], ['A', 'B', 'C'])
        analysis, = old['recalls']
        self.assertEqual(analysis['sections']['A']['verdict'], 'qualified')
        self.assertEqual(analysis['max_failures']['count'], 2)
        self.assertTrue(cli('audit', '--case', self.case)['ok'])


if __name__ == '__main__':
    unittest.main()
