"""Clearance intake, joint minute scheduling and current-minute issuance.

These tests leave the offline exercise records requested by the clearance
task: the three ``{0,2}`` tickets, the R/Q retained schedule with the early
R guard, the A/B/C glue-retest interval evidence story, expiry after close,
SQLite reopen persistence, audit replay from accepted events and the CLI.
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import sysconfig
import unittest

from touchdown_ledger.__main__ import read_json
from touchdown_ledger.audit import audit
from touchdown_ledger.demo import run
from touchdown_ledger.service import seed, show, submit
from touchdown_ledger.store import Records, connect, initialize


ROOT = Path(__file__).resolve().parents[1]

ABC_SEED = {
    'case': 'clearance-abc',
    'sections': [
        {'section': 'A', 'start': 0, 'end': 100, 'width': 1, 'M': 0, 'W': 0, 'D': 0,
         's': 1, 'g': 1, 'b': 0},
        {'section': 'B', 'start': 100, 'end': 200, 'width': 1, 'M': 0, 'W': 0, 'D': 0,
         's': 1, 'g': 1, 'b': 0},
        {'section': 'C', 'start': 200, 'end': 300, 'width': 1, 'M': 0, 'W': 0, 'D': 0,
         's': 1, 'g': 1, 'b': 0},
    ],
    'devices': ['meter'],
    'aircraft': {'b-only': {'q': 2000, 'p': {'A': 0, 'B': 1, 'C': 0}}},
}


def open_points(r):
    return {'A': {'r': r, 'v': 40, 'T': 20}, 'B': {'r': r, 'v': 40, 'T': 20}}


class ClearanceFlowTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / 'clearance.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.case = 'clearance'
        self.counter = 0

    def seed_abc(self, case=None):
        cfg = json.loads(json.dumps(ABC_SEED))
        cfg['case'] = case or self.case
        seed(self.db, cfg)
        return cfg

    def event(self, action, payload, *, minute=None, version=None,
              request=None, fact=None):
        self.counter += 1
        current = show(self.db, self.case)
        key = f'c{self.counter}'
        return dict(case=self.case, request=request or key, fact=fact or key,
                    action=action, payload=payload,
                    version=current['version'] if version is None else version,
                    minute=(current['minute'] + 1 if action == 'drain.minute'
                            else current['minute']) if minute is None else minute)

    def call(self, action, **payload):
        return submit(self.db, self.event(action, payload))

    def open_abc(self, readings=('1', '1', '1')):
        """Calibrate 0..1 and measure A/B/C with the given raw readings."""
        cal = self.call('assure.calibrate', device='meter', z=0, u=1)
        self.assertTrue(cal['ok'], cal)
        facts = {}
        for section, reading in zip(('A', 'B', 'C'), readings):
            result = self.call('assure.measure', section=section, device='meter',
                               points=open_points(reading))
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['details']['passed'], True)
            facts[section] = result['fact']
        snapshot = show(self.db, self.case)
        self.assertEqual(snapshot['available'], ['A', 'B', 'C'])
        store = Records(self.db, self.case)
        for section in snapshot['sections']:
            self.assertEqual(section['state'], 'OPEN', section)
            self.assertEqual(store.get('measurements', section['evidence']['measurement'])['X'],
                             '4/5')
        return facts

    def reopen(self):
        self.db.close()
        reopened = connect(self.path)
        self.addCleanup(reopened.close)
        return reopened

    def test_three_tickets_only_minutes_zero_and_two_third_is_rejected(self):
        self.seed_abc()
        self.open_abc()
        first = submit(self.db, self.event(
            'clearance.book', {'reservation': 't1', 'length': 100, 'minutes': [0, 2]},
            request='book-t1', fact='book-t1'))
        second = submit(self.db, self.event(
            'clearance.book', {'reservation': 't2', 'length': 100, 'minutes': [0, 2]},
            request='book-t2', fact='book-t2'))
        third_request = self.event(
            'clearance.book', {'reservation': 't3', 'length': 100, 'minutes': [0, 2]},
            request='book-t3', fact='book-t3')
        third = submit(self.db, third_request)

        self.assertTrue(first['ok'], first)
        self.assertTrue(second['ok'], second)
        self.assertEqual(first['details']['plan'], {'t1': 0})
        self.assertEqual(second['details']['plan'], {'t1': 0, 't2': 2})
        # Booking receipts are not clearance slips: no locked minute.
        self.assertIsNone(first['details']['locked_minute'])
        self.assertEqual(first['details']['dispatch'], 'WINDOW_PENDING')
        self.assertEqual(second['details']['dispatch'], 'WINDOW_PENDING')

        self.assertFalse(third['ok'])
        self.assertEqual(third['code'], 'CLEARANCE_SCHEDULE_CONFLICT')
        self.assertEqual(third['details']['active'], ['t1', 't2', 't3'])

        store = Records(self.db, self.case)
        self.assertIsNone(store.get('reservations', 't3'))
        self.assertEqual([r['reservation'] for r in store.all('reservations')], ['t1', 't2'])
        self.assertEqual({r['state'] for r in store.all('reservations')}, {'BOOKED'})

        view = show(self.db, self.case, domain='clearance')
        self.assertEqual(view['clearance']['plan'], {'t1': 0, 't2': 2})
        self.assertTrue(view['clearance']['feasible'])
        rejected_receipt = show(self.db, self.case, request=third_request['request'])
        self.assertEqual(rejected_receipt['receipt']['code'], 'CLEARANCE_SCHEDULE_CONFLICT')
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_retained_joint_plan_keeps_r_off_zero_for_q(self):
        self.seed_abc(case='rq')
        self.case = 'rq'
        self.open_abc()

        r_book = submit(self.db, self.event(
            'clearance.book', {'reservation': 'R', 'length': 100, 'minutes': [0, 2]},
            request='book-R', fact='book-R'))
        self.assertTrue(r_book['ok'], r_book)
        self.assertEqual(r_book['details']['plan'], {'R': 0})
        self.assertIsNone(r_book['details']['locked_minute'])

        q_book = submit(self.db, self.event(
            'clearance.book', {'reservation': 'Q', 'length': 100, 'minutes': [0]},
            request='book-Q', fact='book-Q'))
        self.assertTrue(q_book['ok'], q_book)
        # Keeping the whole-set plan (instead of locking R's earliest minute)
        # assigns the pinned Q to 0 and leaves R at 2.
        self.assertEqual(q_book['details']['plan'], {'Q': 0, 'R': 2})

        # R reaches the window first at minute 0; issuing it at 0 would leave
        # Q with no legal minute, so the issue is refused and R is not used.
        r_at_zero = submit(self.db, self.event(
            'clearance.issue', {'reservation': 'R'}, request='issue-R-0', fact='issue-R-0'))
        self.assertFalse(r_at_zero['ok'])
        self.assertEqual(r_at_zero['code'], 'CLEARANCE_REMAINING_INFEASIBLE')
        self.assertEqual(r_at_zero['details']['remaining'], ['Q'])
        store = Records(self.db, self.case)
        self.assertEqual({r['reservation']: r['state'] for r in store.all('reservations')},
                         {'R': 'BOOKED', 'Q': 'BOOKED'})
        self.assertEqual(store.all('clearances'), [])

        # Q can take minute 0 because R still has minute 2 after the slip.
        q_issue = self.call('clearance.issue', reservation='Q')
        self.assertTrue(q_issue['ok'], q_issue)
        self.assertEqual(q_issue['minute'], 0)
        self.assertEqual(q_issue['details']['interval'], {'start': 0, 'end': 100, 'length': 100})
        self.assertEqual(q_issue['details']['remaining_plan'], {'R': 2})

        # Advance the clock twice through normal book closes (dry rain).
        rain = self.call('drain.rain', rain='dry', start=0, end=3, I=0)
        self.assertTrue(rain['ok'], rain)
        close_one = self.call('drain.minute')
        self.assertEqual(close_one['minute'], 1)
        self.assertEqual(close_one['details']['reservations_expired'], [])
        close_two = self.call('drain.minute')
        self.assertEqual(close_two['minute'], 2)
        self.assertEqual(close_two['details']['reservations_expired'], [])

        r_issue = self.call('clearance.issue', reservation='R')
        self.assertTrue(r_issue['ok'], r_issue)
        self.assertEqual(r_issue['minute'], 2)
        self.assertEqual(r_issue['details']['interval'], {'start': 0, 'end': 100, 'length': 100})

        store = Records(self.db, self.case)
        self.assertEqual(sorted(c['minute'] for c in store.all('clearances')), [0, 2])
        states = {r['reservation']: (r['state'], r['clearance'], r['issued_minute'])
                  for r in store.all('reservations')}
        self.assertEqual(states['Q'], ('ISSUED', q_issue['fact'], 0))
        self.assertEqual(states['R'], ('ISSUED', r_issue['fact'], 2))

        self.assertTrue(audit(self.db, self.case)['ok'])
        reopened = self.reopen()
        reopened_store = Records(reopened, self.case)
        self.assertEqual(sorted(c['minute'] for c in reopened_store.all('clearances')), [0, 2])
        reopened_view = show(reopened, self.case, domain='clearance')
        self.assertEqual({r['reservation']: r['state']
                           for r in reopened_view['clearance']['reservations']},
                         {'R': 'ISSUED', 'Q': 'ISSUED'})
        self.assertTrue(audit(reopened, self.case)['ok'])

    def test_abc_glue_blocks_crossing_then_retest_signs_interval(self):
        self.seed_abc()
        facts = self.open_abc()

        book = submit(self.db, self.event(
            'clearance.book', {'reservation': 'abc-250', 'length': 250, 'minutes': [0]},
            request='book-abc', fact='book-abc'))
        self.assertTrue(book['ok'], book)

        # Ordinary deposit entry: one aircraft that distributes its 2000 g
        # exclusively onto section B (q=2000, p_B=1, n=1).
        deposit = self.call('deposit.landing', aircraft='b-only', shift='glue-b', n=1)
        self.assertTrue(deposit['ok'], deposit)
        b_line = next(line for line in deposit['details']['postings'] if line['section'] == 'B')
        self.assertEqual((b_line['delta_g'], b_line['after_g']), ('2000', '2000'))
        a_line = next(line for line in deposit['details']['postings'] if line['section'] == 'A')
        c_line = next(line for line in deposit['details']['postings'] if line['section'] == 'C')
        self.assertEqual((a_line['after_g'], c_line['after_g']), ('0', '0'))

        snapshot = show(self.db, self.case)
        self.assertEqual(snapshot['available'], ['A', 'C'])
        b_section = next(s for s in snapshot['sections'] if s['section'] == 'B')
        self.assertEqual(b_section['state'], 'NEEDS_TEST')
        self.assertIn('SURFACE_CHANGED', b_section['reasons'])

        blocked_request = self.event(
            'clearance.issue', {'reservation': 'abc-250'},
            request='issue-blocked', fact='issue-blocked')
        blocked = submit(self.db, blocked_request)
        self.assertFalse(blocked['ok'])
        self.assertEqual(blocked['code'], 'CLEARANCE_NO_INTERVAL')
        self.assertEqual(blocked['details']['available'], ['A', 'C'])
        self.assertEqual([run['sections'] for run in blocked['details']['open_runs']],
                         [['A'], ['C']])

        store = Records(self.db, self.case)
        self.assertEqual(store.get('reservations', 'abc-250')['state'], 'BOOKED')
        self.assertIsNone(store.get('reservations', 'abc-250')['clearance'])
        self.assertEqual(store.all('clearances'), [])
        # The refused attempt is still queryable through its transport receipt.
        self.assertEqual(show(self.db, self.case, request='issue-blocked')['receipt']['code'],
                         'CLEARANCE_NO_INTERVAL')

        # Same minute: re-measure B with raw reading 7/8 at both points.
        retest = submit(self.db, self.event(
            'assure.measure',
            {'device': 'meter', 'section': 'B', 'points': open_points('7/8')},
            request='mB2-request', fact='mB2'))
        self.assertTrue(retest['ok'], retest)
        self.assertEqual((retest['details']['X'], retest['details']['P']), ('7/10', '7/10'))
        self.assertTrue(retest['details']['passed'])
        self.assertEqual(retest['states']['B']['state'], 'OPEN')

        # A NEW transport request processes the same reservation.
        issue_request = self.event(
            'clearance.issue', {'reservation': 'abc-250'},
            request='issue-ok-request', fact='issue-ok-fact')
        issued = submit(self.db, issue_request)
        self.assertTrue(issued['ok'], issued)
        slip = issued['details']
        self.assertEqual(slip['kind'], 'CLEARANCE')
        self.assertEqual(slip['minute'], 0)
        self.assertEqual(slip['interval'], {'start': 0, 'end': 250, 'length': 250})
        self.assertEqual([c['section'] for c in slip['credentials']], ['A', 'B', 'C'])
        by_section = {c['section']: c for c in slip['credentials']}
        self.assertEqual(by_section['A']['measurement'], facts['A'])
        self.assertEqual(by_section['C']['measurement'], facts['C'])
        # B's credential must cite the NEW measurement (7/8 -> 7/10).
        self.assertEqual(by_section['B']['measurement'], 'mB2')
        self.assertEqual(by_section['B']['X'], '7/10')
        self.assertEqual(by_section['B']['P'], '7/10')
        self.assertEqual((by_section['B']['surface_generation'],
                          by_section['B']['measurement_surface_generation']), (1, 1))
        self.assertEqual(by_section['C']['length'], 50)
        self.assertEqual(issued['states']['B']['evidence']['measurement'], 'mB2')
        self.assertEqual(issued['states']['B']['state'], 'OPEN')

        reservation = store.get('reservations', 'abc-250')
        self.assertEqual(reservation['state'], 'ISSUED')
        self.assertEqual(reservation['clearance'], 'issue-ok-fact')
        self.assertEqual(reservation['issued_minute'], 0)
        self.assertEqual(reservation['interval'], {'start': 0, 'end': 250, 'length': 250})

        # Resending the exact successful submission returns the original slip.
        resent = submit(self.db, issue_request)
        self.assertEqual(resent, issued)
        # Same business fact under a new transport request replays too.
        fact_replay = submit(self.db, dict(issue_request, request='issue-fact-replay'))
        self.assertEqual(fact_replay, issued)

        # Another fact trying to sign the same reservation is refused and the
        # reservation is consumed exactly once.
        again = submit(self.db, self.event(
            'clearance.issue', {'reservation': 'abc-250'},
            request='issue-again-request', fact='issue-again-fact'))
        self.assertFalse(again['ok'])
        self.assertEqual(again['code'], 'RESERVATION_ISSUED')
        self.assertEqual(len(store.all('clearances')), 1)
        self.assertEqual(Records(self.db, self.case).get('reservations', 'abc-250')
                         ['clearance'], 'issue-ok-fact')

        verification = audit(self.db, self.case)
        self.assertTrue(verification['ok'], verification.get('differences'))
        self.assertEqual(verification['events'], 8)

        # Close and reopen: slip and reservation status survive, audit replays.
        reopened = self.reopen()
        reopened_store = Records(reopened, self.case)
        reopened_slips = reopened_store.all('clearances')
        self.assertEqual(len(reopened_slips), 1)
        self.assertEqual(reopened_slips[0]['id'], 'issue-ok-fact')
        self.assertEqual(reopened_slips[0]['interval'], {'start': 0, 'end': 250, 'length': 250})
        self.assertEqual(
            next(c for c in reopened_slips[0]['credentials'] if c['section'] == 'B')
            ['measurement'], 'mB2')
        reopened_reservation = reopened_store.get('reservations', 'abc-250')
        self.assertEqual((reopened_reservation['state'], reopened_reservation['clearance']),
                         ('ISSUED', 'issue-ok-fact'))
        reopened_view = show(reopened, self.case, domain='clearance')
        self.assertEqual(reopened_view['clearance']['reservations'][0]['state'], 'ISSUED')
        self.assertTrue(audit(reopened, self.case)['ok'])

    def test_close_expires_missed_reservation_and_frees_its_minute(self):
        self.seed_abc(case='expiry')
        self.case = 'expiry'
        self.open_abc(readings=('1', '1', '1'))

        late = self.call('clearance.book', reservation='late', length=50, minutes=[0])
        self.assertTrue(late['ok'], late)
        self.assertTrue(self.call('drain.rain', rain='dry', start=0, end=2, I=0)['ok'])
        closed = self.call('drain.minute')
        self.assertEqual(closed['minute'], 1)
        self.assertEqual(closed['details']['reservations_expired'], ['late'])

        store = Records(self.db, self.case)
        self.assertEqual(store.get('reservations', 'late')['state'], 'EXPIRED')
        self.assertEqual(store.get('reservations', 'late')['expired_minute'], 1)

        # A booking whose candidates are all already past is rejected at intake.
        past = self.call('clearance.book', reservation='past', length=50, minutes=[0])
        self.assertFalse(past['ok'])
        self.assertEqual(past['code'], 'CLEARANCE_MINUTES')

        # The expired ticket no longer occupies later positions: a minute-1
        # ticket is accepted with a plan containing only itself.
        nxt = self.call('clearance.book', reservation='next', length=50, minutes=[1])
        self.assertTrue(nxt['ok'], nxt)
        self.assertEqual(nxt['details']['plan'], {'next': 1})

        late_issue = self.call('clearance.issue', reservation='late')
        self.assertFalse(late_issue['ok'])
        self.assertEqual(late_issue['code'], 'RESERVATION_EXPIRED')

        next_issue = self.call('clearance.issue', reservation='next')
        self.assertTrue(next_issue['ok'], next_issue)
        self.assertEqual((next_issue['minute'], next_issue['details']['interval']),
                         (1, {'start': 0, 'end': 50, 'length': 50}))
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_booking_validation_unknown_reservation_and_minute_rules(self):
        self.seed_abc(case='rules')
        self.case = 'rules'
        self.open_abc()

        bad_length = self.call('clearance.book', reservation='bad-length', length=0, minutes=[0])
        self.assertEqual(bad_length['code'], 'INVALID_INPUT')
        empty_minutes = self.call('clearance.book', reservation='empty-min', length=10, minutes=[])
        self.assertEqual(empty_minutes['code'], 'CLEARANCE_BAD_MINUTES')
        duplicate_minutes = self.call('clearance.book', reservation='dup-min', length=10,
                                      minutes=[0, 0])
        self.assertEqual(duplicate_minutes['code'], 'CLEARANCE_BAD_MINUTES')
        bad_number = self.call('clearance.book', reservation='bad-num', length=10, minutes=[0, 'x'])
        self.assertEqual(bad_number['code'], 'INVALID_INPUT')

        booked = self.call('clearance.book', reservation='q1', length=100, minutes=[0, 2])
        self.assertTrue(booked['ok'], booked)
        duplicate_id = submit(self.db, self.event(
            'clearance.book', {'reservation': 'q1', 'length': 100, 'minutes': [0, 2]},
            request='book-q1-again', fact='book-q1-again'))
        self.assertEqual(duplicate_id['code'], 'RESERVATION_EXISTS')

        unknown = self.call('clearance.issue', reservation='ghost')
        self.assertEqual(unknown['code'], 'CLEARANCE_UNKNOWN_RESERVATION')

        future = self.call('clearance.book', reservation='future', length=100, minutes=[2])
        self.assertTrue(future['ok'], future)
        not_now = self.call('clearance.issue', reservation='future')
        self.assertEqual(not_now['code'], 'CLEARANCE_MINUTE_NOT_ALLOWED')

        view = show(self.db, self.case, domain='clearance')
        self.assertEqual({r['reservation']: r['state'] for r in view['ledger']['reservations']},
                         {'q1': 'BOOKED', 'future': 'BOOKED'})
        self.assertEqual(view['clearance']['plan'], {'q1': 0, 'future': 2})
        self.assertTrue(audit(self.db, self.case)['ok'])

    def test_demo_fixture_clearance_abc_replays_with_audit(self):
        result = run(self.path, 'clearance-abc', scenario_loader=read_json)
        self.assertTrue(result['ok'],
                        [(step['step'], step['result'].get('code')) for step in result['steps']])
        steps = {step['step']: step['result'] for step in result['steps']}
        self.assertEqual(steps['abc-issue-blocked-cross-b']['code'], 'CLEARANCE_NO_INTERVAL')
        slip = steps['abc-issue-ok']['details']
        self.assertEqual(slip['interval'], {'start': 0, 'end': 250, 'length': 250})
        b_credential = next(c for c in slip['credentials'] if c['section'] == 'B')
        self.assertEqual(b_credential['measurement'], 'abc-mB2')
        # The identical resend step拿回原签单.
        self.assertEqual(steps['abc-resend-issue'], steps['abc-issue-ok'])
        self.assertEqual(steps['abc-issue-other-fact']['code'], 'RESERVATION_ISSUED')
        self.assertTrue(result['audit']['ok'])
        self.assertEqual(result['audit']['events'], 8)


class ClearanceCliTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.db = self.directory / 'cli-clearance.db'
        self.python = sys.executable or str(Path(sysconfig.get_config_var('BINDIR')) / 'python3')

    def cli(self, *args, code=0):
        process = subprocess.run(
            [self.python, '-B', '-m', 'touchdown_ledger', '--db', str(self.db), *args],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        return json.loads(process.stdout)

    def write_json(self, name, value):
        path = self.directory / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return path

    @staticmethod
    def envelope(request, fact, action, minute, version, payload, case='cli-abc'):
        return {'case': case, 'request': request, 'fact': fact, 'action': action,
                'minute': minute, 'version': version, 'payload': payload}

    def test_cli_full_flow_close_reopen_query_and_audit(self):
        self.assertEqual(self.cli('init')['schema_version'], 1)
        cli_seed = json.loads(json.dumps(ABC_SEED))
        cli_seed['case'] = 'cli-abc'
        seed_path = self.write_json('seed.json', cli_seed)
        self.assertEqual(self.cli('seed', '--file', str(seed_path))['seq'], 0)

        version = 0
        cal_path = self.write_json('cal.json', self.envelope(
            'cli-cal-req', 'cli-cal', 'assure.calibrate', 0, version,
            {'device': 'meter', 'z': 0, 'u': 1}))
        version = self.cli('assure', 'calibrate', '--file', str(cal_path))['version']
        self.assertEqual(version, 1)

        for section, fact, reading, expected_version in (
                ('A', 'cli-mA', 1, 2), ('B', 'cli-mB1', 1, 3), ('C', 'cli-mC', 1, 4)):
            path = self.write_json(f'measure-{section}.json', self.envelope(
                f'{fact}-req', fact, 'assure.measure', 0, version,
                {'device': 'meter', 'section': section, 'points': open_points(reading)}))
            response = self.cli('assure', 'measure', '--file', str(path))
            self.assertEqual(response['version'], expected_version)
            version = expected_version

        book_path = self.write_json('book.json', self.envelope(
            'cli-book-req', 'cli-book', 'clearance.book', 0, version,
            {'reservation': 'cli-250', 'length': 250, 'minutes': [0]}))
        booked = self.cli('clearance', 'book', '--file', str(book_path))
        self.assertTrue(booked['ok'])
        self.assertEqual(booked['details']['dispatch'], 'WINDOW_PENDING')
        self.assertIsNone(booked['details']['locked_minute'])
        version = booked['version']

        deposit_path = self.write_json('deposit.json', self.envelope(
            'cli-dep-req', 'cli-dep-b', 'deposit.landing', 0, version,
            {'aircraft': 'b-only', 'shift': 'cli-shift-b', 'n': 1}))
        deposited = self.cli('deposit', 'landing', '--file', str(deposit_path))
        self.assertEqual(next(l for l in deposited['details']['postings']
                             if l['section'] == 'B')['delta_g'], '2000')
        version = deposited['version']

        blocked_path = self.write_json('issue-blocked.json', self.envelope(
            'cli-issue-blocked-req', 'cli-issue-blocked', 'clearance.issue', 0, version,
            {'reservation': 'cli-250'}))
        blocked = self.cli('clearance', 'issue', '--file', str(blocked_path), code=2)
        self.assertEqual(blocked['code'], 'CLEARANCE_NO_INTERVAL')

        show_blocked = self.cli('show', '--case', 'cli-abc', '--request', 'cli-issue-blocked-req')
        self.assertEqual(show_blocked['receipt']['code'], 'CLEARANCE_NO_INTERVAL')
        runway = self.cli('show', '--case', 'cli-abc')
        self.assertEqual(runway['available'], ['A', 'C'])

        retest_path = self.write_json('retest-b.json', self.envelope(
            'cli-mB2-req', 'cli-mB2', 'assure.measure', 0, version,
            {'device': 'meter', 'section': 'B', 'points': open_points('7/8')}))
        retested = self.cli('assure', 'measure', '--file', str(retest_path))
        self.assertEqual((retested['details']['X'], retested['details']['P']), ('7/10', '7/10'))
        version = retested['version']

        issue_path = self.write_json('issue-ok.json', self.envelope(
            'cli-issue-ok-req', 'cli-issue-ok', 'clearance.issue', 0, version,
            {'reservation': 'cli-250'}))
        issued = self.cli('clearance', 'issue', '--file', str(issue_path))
        self.assertTrue(issued['ok'], issued)
        self.assertEqual(issued['details']['interval'], {'start': 0, 'end': 250, 'length': 250})
        self.assertEqual(next(c for c in issued['details']['credentials']
                              if c['section'] == 'B')['measurement'], 'cli-mB2')

        # Re-running the same CLI request file (a fresh process) returns the
        # original slip from the transport receipt.
        resent = self.cli('clearance', 'issue', '--file', str(issue_path))
        self.assertEqual(resent, issued)

        again_path = self.write_json('issue-again.json', self.envelope(
            'cli-issue-again-req', 'cli-issue-again', 'clearance.issue', 0,
            issued['version'], {'reservation': 'cli-250'}))
        again = self.cli('clearance', 'issue', '--file', str(again_path), code=2)
        self.assertEqual(again['code'], 'RESERVATION_ISSUED')

        clearance_view = self.cli('clearance', 'show', '--case', 'cli-abc')
        self.assertEqual(clearance_view['clearance']['reservations'][0]['state'], 'ISSUED')
        self.assertEqual(clearance_view['ledger']['clearances'][0]['id'], 'cli-issue-ok')

        audit_result = self.cli('audit', '--case', 'cli-abc')
        self.assertTrue(audit_result['ok'], audit_result)
        self.assertEqual(audit_result['events'], 8)

        # A final read-only process proves the file was closed and reopened.
        reopened_view = self.cli('clearance', 'show', '--case', 'cli-abc',
                                 '--request', 'cli-issue-ok-req')
        self.assertEqual(reopened_view['receipt']['details']['interval'],
                         {'start': 0, 'end': 250, 'length': 250})


if __name__ == '__main__':
    unittest.main()
