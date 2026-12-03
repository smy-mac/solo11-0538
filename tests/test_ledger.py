"""Baseline for persisted decisions and the three recovery paths."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import json
import sqlite3
import subprocess
import sys
import sysconfig
import unittest

import touchdown_ledger
from touchdown_ledger.__main__ import read_json
from touchdown_ledger.audit import audit
from touchdown_ledger.demo import FIXTURES, run
from touchdown_ledger.inputs import Rejected
from touchdown_ledger.service import seed, show, submit
from touchdown_ledger.store import Records, connect, initialize


ROOT = Path(__file__).resolve().parents[1]


def fixture(name):
    return read_json(FIXTURES / f'{name}.json')


def section(snapshot, name='S'):
    return next(s for s in snapshot['sections'] if s['section'] == name)


def points(r, other=None, v=40, T=20):
    return {'A': dict(r=r, v=v, T=T), 'B': dict(r=r if other is None else other, v=v, T=T)}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / 'ledger.db'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.case = 'isolated'
        self.counter = 0

    def initial(self, mass=0, **changes):
        cfg = fixture('deposit-ok')['seed']
        cfg['case'] = self.case
        cfg['sections'][0].update(dict(M=mass, **changes))
        seed(self.db, cfg)
        return cfg

    def event(self, action, version=None, minute=None, **payload):
        self.counter += 1
        current = show(self.db, self.case)
        key = f'e{self.counter}'
        return dict(case=self.case, request=key, fact=key, action=action, payload=payload,
                    version=current['version'] if version is None else version,
                    minute=current['minute']+int(action == 'drain.minute') if minute is None else minute)

    def call(self, action, **payload):
        return submit(self.db, self.event(action, **payload))

    def demo(self, name):
        result = run(self.path, name, scenario_loader=read_json)
        self.assertTrue(result['ok'], [(s['step'],s['result'].get('code')) for s in result['steps']])
        return result, {s['step']: s['result'] for s in result['steps']}, Records(self.db, name)

    def test_import_and_seed_normalization(self):
        module = Path(touchdown_ledger.__file__).resolve()
        print(f'Imported module: {module}', flush=True)
        self.assertEqual(module, ROOT / 'touchdown_ledger' / '__init__.py')
        self.assertEqual(initialize(self.db)['schema_version'], 1)
        cfg = self.initial()
        cfg['sections'].reverse()
        cfg['sections'][1]['M'] = '0/15'
        cfg['aircraft']['trainer']['p']['S'] = '0.75'
        self.assertEqual(seed(self.db, cfg)['needs_test'], ['S','N'])
        cfg['sections'][1]['W'] = 1
        with self.assertRaisesRegex(Rejected, 'SEED_CONFLICT'):
            seed(self.db, cfg)
        cfg['case'] = 'broken'
        cfg['sections'][0]['start'] = 11
        with self.assertRaisesRegex(Rejected, 'INVALID_INPUT'):
            seed(self.db, cfg)
        self.assertIsNone(self.db.execute('SELECT id FROM cases WHERE id=?', ('broken',)).fetchone())

    def test_independent_deposit_mass_and_rejections(self):
        result, steps, store = self.demo('deposit-ok')
        lines = steps['distributed']['details']['postings']
        self.assertEqual([(s['delta_g'],s['density_g_m2']) for s in lines], [('6000','60'),('2000','20')])
        self.assertEqual(sum(F(s['delta_g']) for s in lines), F(8000))
        self.assertEqual(result['final']['available'], ['N'])
        self.assertEqual(section(result['final'], 'N')['surface_gen'], 1)
        self.assertEqual(store.get('sections', 'S')['M'], '14000')
        self.assertEqual(len(store.all('deposits')), 4)
        _, failures, fail_store = self.demo('deposit-fail')
        self.assertEqual(failures['missing-probability']['code'], 'INVALID_DISTRIBUTION')
        self.assertEqual(failures['changed-flight-count']['code'], 'SHIFT_CONFLICT')
        self.assertEqual(len(fail_store.all('landings')), 1)
        self.assertEqual(fail_store.get('sections', 'N')['M'], '2000')

    def test_independent_groove_versions_and_failure(self):
        _, steps, store = self.demo('drain-ok')
        first, second = store.all('water', section='S')
        self.assertEqual((first['capacity_mm'], first['after_mm']), ('1/2','1/2'))
        self.assertEqual(steps['observation']['details']['groove_version'], 0)
        self.assertEqual((second['capacity_mm'], second['after_mm'], second['groove_version']), ('1','1/2',1))
        self.assertEqual(steps['clear']['details']['W'], '1/2')
        _, failed, fs = self.demo('drain-fail')
        self.assertEqual(failed['missing-rain']['minute'], 0)
        self.assertEqual(failed['overlap']['code'], 'RAIN_OVERLAP')
        self.assertEqual(fs.get('sections','S')['groove_version'], 0)
        self.assertEqual(fs.all('grooves'), [])

    def test_independent_assurance_and_work_rejections(self):
        result, steps, store = self.demo('assure-ok')
        self.assertEqual(result['final']['available'], ['S','N'])
        self.assertEqual(steps['finish']['states']['S']['state'], 'NEEDS_TEST')
        self.assertEqual(steps['retest']['details']['X'], '23/40')
        self.assertEqual(store.get('orders','w')['state'], 'COMPLETE')
        _, steps, store = self.demo('assure-fail')
        self.assertEqual(steps['hard']['code'], 'DAMAGE_LIMIT')
        self.assertEqual(steps['hard-after-finish']['code'], 'WORK_NOT_ACTIVE')
        self.assertEqual(len(store.all('strips')), 1)
        self.assertEqual(store.get('sections','S')['D'], '1/2')

    def test_landing_rain_gap_dry_retest_and_old_handover(self):
        result, steps, store = self.demo('joint-landing-rain')
        self.assertEqual(steps['morning'], steps['repeat-shift'])
        self.assertEqual(steps['wet-minute-1']['states']['S']['reasons'], ['WATER_CHANGED'])
        self.assertEqual(steps['boundary']['details']['P'], '1/2')
        self.assertEqual(steps['boundary']['states']['S']['state'], 'OPEN')
        self.assertEqual(steps['low']['states']['S']['state'], 'BLOCKED')
        self.assertEqual(steps['rain-gap']['minute'], 2)
        self.assertEqual([r['after_mm'] for r in store.all('water',section='S')], ['1','2','1','0'])
        self.assertEqual(steps['dry-minute-4']['states']['S']['state'], 'NEEDS_TEST')
        self.assertEqual(section(result['final'])['M'], '4000')
        self.assertEqual(result['final']['available'], ['S'])
        old = steps['dry-handover']
        self.assertEqual(store.get('handovers', old['fact'])['available'], ['S','N'])
        self.assertEqual(show(self.db, result['case'], at=(old['minute'],old['seq']))['available'], ['S','N'])
        again, _, _ = self.demo('joint-landing-rain')
        self.assertEqual(again['final'], result['final'])

    def test_local_work_damage_rollback_and_disagreement_recovery(self):
        result, steps, store = self.demo('joint-work-retest')
        self.assertEqual(steps['close']['states']['S']['state'], 'WORK_CLOSED')
        self.assertEqual(steps['hard']['details']['predicted_D'], '3/2')
        hard = steps['hard']
        before = show(self.db, result['case'], at=(hard['minute'],hard['seq']))
        self.assertEqual((section(before)['M'], section(before)['D'], section(before)['state']),
                         ('8000','0','WORK_CLOSED'))
        self.assertEqual(steps['gentle']['details']['removed_g'], '4000')
        self.assertEqual(steps['disagreement']['details']['disagreement'], '3/40')
        self.assertEqual(steps['disagreement']['details']['reasons'], ['MODEL_DISAGREEMENT'])
        self.assertEqual(steps['corrected']['details']['points']['A']['x'], '23/40')
        self.assertEqual(len(store.all('measurements',section='S')), 3)
        self.assertEqual(len(store.all('strips',work='w')), 1)
        self.assertEqual(section(result['final'],'N')['measurement'], steps['open-n']['fact'])
        self.assertEqual(result['final']['available'], ['S','N'])

    def test_water_rollback_clear_and_calibration_expiry_recovery(self):
        result, steps, store = self.demo('joint-drain-expiry')
        interruption = steps['interrupted']
        self.assertEqual(interruption['code'], 'STORAGE_ERROR')
        self.assertEqual(interruption['snapshot']['minute'], 0)
        self.assertEqual(steps['degenerate-calibration']['code'], 'CALIBRATION_SPAN')
        self.assertEqual(steps['wet-pass']['details']['X'], '11/20')
        self.assertEqual(steps['wet-pass']['details']['calibration_gen'], 1)
        self.assertEqual(steps['over-clear']['code'], 'CLEAR_AMOUNT')
        self.assertEqual(steps['clear']['states']['S']['reasons'], ['WATER_CHANGED'])
        self.assertEqual(steps['clear']['details']['W'], '1/2')
        lines = store.all('water',section='S')
        self.assertEqual(len(lines), 10)
        self.assertEqual((lines[0]['in_mm'], lines[0]['out_mm'], lines[0]['after_mm']), ('1','1/2','1/2'))
        self.assertEqual((lines[1]['out_mm'], lines[1]['after_mm']), ('1/2','0'))
        self.assertEqual(steps['expired']['code'], 'CALIBRATION_EXPIRED')
        self.assertIn('CALIBRATION_EXPIRED', steps['dry-minute-10']['states']['S']['reasons'])
        self.assertEqual(steps['recalibrated']['details']['X'], '3/5')
        self.assertEqual(section(result['final'])['state'], 'OPEN')
        self.assertEqual(len(store.all('calibrations')), 2)

    def test_water_storage_failpoint_and_lost_receipt_independent_branch(self):
        self.initial(b='1/2')
        self.call('drain.rain',rain='wet',start=0,end=2,I=60)
        req = self.event('drain.minute')
        def injected(point):
            if point == 'after_first_water':
                self.assertEqual(len(Records(self.db,self.case).all('water')), 1)
                raise sqlite3.OperationalError(point)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'after_first_water'):
            submit(self.db, req, fault=injected)
        with closing(connect(self.path)) as reopened:
            self.assertEqual(show(reopened,self.case)['minute'], 0)
            self.assertEqual(Records(reopened,self.case).all('water'), [])
            with self.assertRaisesRegex(Rejected,'UNKNOWN_REQUEST'):
                show(reopened,self.case,request=req['request'])
            first = submit(reopened,req)
            self.assertEqual(len(first['details']['postings']), 2)
        self.case = 'lost-receipt-branch'
        self.initial(b='1/2')
        self.call('drain.rain',rain='wet',start=0,end=1,I=60)
        next_req = self.event('drain.minute')
        def lost(point):
            if point == 'after_commit':
                raise sqlite3.OperationalError(point)
        with self.assertRaisesRegex(sqlite3.OperationalError,'after_commit'):
            submit(self.db,next_req,fault=lost)
        with closing(connect(self.path)) as reopened:
            same = submit(reopened,next_req)
            other = submit(reopened,dict(next_req,request='new',version=0))
            self.assertEqual(same, other)
            self.assertEqual(same['seq'], 1)
            store = Records(reopened,self.case)
            self.assertEqual(len(store.all('water')), 2)
            self.assertEqual(store.get('sections','S')['W'], '1/2')
            self.assertTrue(audit(reopened,self.case)['ok'])

    def test_overflow_mass_balance_and_rain_transition_no_depth_change(self):
        self.initial(W=5,s=0)
        self.call('assure.calibrate',device='meter',z=0,u='4/5')
        self.call('assure.measure',section='S',device='meter',points=points('0.3'))
        future = self.call('drain.rain',rain='max',start=0,end=1,I=300)
        self.assertEqual(future['affected'], [])
        self.assertEqual(section(show(self.db,self.case))['state'], 'BLOCKED')
        self.call('drain.rain',rain='adjacent',start=1,end=2,I=300)
        first = self.call('drain.minute')
        second = self.call('drain.minute')
        self.assertEqual(first['states']['S']['reasons'], ['WATER_CHANGED'])
        self.assertEqual([first['details']['rain'],second['details']['rain']], ['max','adjacent'])
        self.assertEqual(section(show(self.db,self.case))['water_gen'], 1)
        for result in (first,second):
            row = result['details']['postings'][0]
            values = {k:F(row[k]) for k in ('before_mm','in_mm','out_mm','spill_mm','after_mm')}
            self.assertEqual(values['spill_mm'], 5)
            self.assertEqual(values['before_mm']+values['in_mm'],
                             values['out_mm']+values['spill_mm']+values['after_mm'])
        self.assertEqual(self.call('drain.minute')['code'], 'RAIN_GAP')

    def test_exact_disagreement_and_device_replacement(self):
        self.initial(4000,W=1)
        self.call('assure.calibrate',device='meter',z=0,u='0.8')
        response = self.call('assure.measure',section='S',device='meter',points=points('0.56','0.55'))
        self.assertEqual((response['details']['P'], response['details']['X'], response['details']['disagreement']),
                         ('1/2','11/20','1/20'))
        self.assertTrue(response['details']['passed'])
        high = self.call('assure.measure',section='S',device='meter',points=points('0.55000000001'))
        self.assertEqual(high['states']['S']['state'], 'BLOCKED')
        self.assertEqual(self.call('assure.measure',section='S',device='meter',
                                   points={'A': points(0)['A']})['code'], 'MEASUREMENT_COVERAGE')
        fresh = self.call('assure.calibrate',device='meter',z='1/5',u='2/5')
        self.assertEqual(fresh['states']['S']['reasons'], ['CALIBRATION_REPLACED'])
        self.assertEqual(fresh['states']['S']['evidence']['measurement'], high['fact'])
        clipped = self.call('assure.measure',section='S',device='meter',points=points(1,0,v=50,T=40))
        self.assertEqual((clipped['details']['points']['A']['x'],clipped['details']['points']['B']['x']),('1','0'))

    def test_write_key_conflicts_and_retry_after_rejection(self):
        self.initial()
        rain = self.event('drain.rain',rain='wet',start=0,end=1,I='3/2')
        accepted = submit(self.db,rain)
        equivalent = dict(rain,payload=dict(rain['payload'], I='1.50'))
        self.assertEqual(submit(self.db,equivalent), accepted)
        changed = dict(rain,payload=dict(rain['payload'],I=3))
        self.assertEqual(submit(self.db,changed)['code'], 'REQUEST_CONFLICT')
        self.assertEqual(submit(self.db,dict(changed,request='other'))['code'], 'FACT_CONFLICT')
        self.assertEqual(submit(self.db,dict(equivalent,request='replay',version=999)), accepted)
        bad = self.event('deposit.landing',version=0,aircraft='trainer',shift='retry',n=1)
        refused = submit(self.db,bad)
        self.assertEqual(refused['code'], 'VERSION_CONFLICT')
        accepted2 = submit(self.db,dict(bad,request='corrected',version=1))
        self.assertEqual(accepted2['version'], 2)
        self.assertEqual(show(self.db,self.case,request=bad['request'])['receipt'], refused)
        self.assertEqual(submit(self.db,bad), refused)

    def test_multiple_passes_use_remaining_mass_and_damage_endpoint(self):
        self.initial(8000)
        self.call('assure.close',section='S',work='first')
        self.assertEqual(self.call('assure.close',section='S',work='stacked')['code'], 'WORK_ACTIVE')
        for remaining in ('4000','2000'):
            result = self.call('assure.strip',work='first',a=50,method='gentle')
            self.assertEqual(result['details']['after_g'], remaining)
        self.assertEqual(result['details']['after_D'], '1')
        self.assertEqual(self.call('assure.strip',work='first',a='1/100',method='gentle')['code'], 'DAMAGE_LIMIT')
        self.assertTrue(self.call('assure.finish',work='first')['ok'])
        self.call('assure.close',section='N',work='empty')
        self.assertEqual(self.call('assure.strip',work='empty',a=50,method='gentle')['code'], 'NO_REMOVAL')
        ledger = Records(self.db,self.case)
        self.assertEqual(len(ledger.all('strips',work='first')), 2)
        self.assertEqual(ledger.all('strips',work='empty'), [])

    def test_numeric_and_time_boundaries_and_groove_increase(self):
        self.initial(b='1/2')
        for bad in [True, 1.0, '1/0', '-1', '301', '1e2']:
            self.assertEqual(self.call('drain.rain',rain='a',start=0,end=1,I=bad)['code'], 'INVALID_INPUT')
        self.assertEqual(self.call('drain.rain',rain='a',start=0,end=1441,I=0)['code'], 'RAIN_INTERVAL')
        self.assertEqual(self.call('drain.rain',rain='a',start=0,end=1440,I=0)['version'], 1)
        self.assertEqual(self.call('drain.minute',minute=2)['code'], 'MINUTE_CONFLICT')
        check = self.call('drain.inspect',section='S',source='survey',b=1)
        self.assertEqual((check['details']['before'],check['details']['after']),('1/2','1'))
        self.assertEqual(self.call('drain.clear',section='S',source='survey',delta=0)['code'], 'CLEAR_AMOUNT')
        self.assertEqual(self.call('drain.minute')['seq'], 1)
        self.assertEqual(self.call('drain.rain',rain='past',start=0,end=1,I=0)['code'], 'RAIN_INTERVAL')

    def test_concurrent_expected_version(self):
        self.initial()
        requests = [self.event('deposit.landing',aircraft='trainer',shift=str(i),n=1) for i in range(2)]
        barrier = Barrier(2)
        def compete(req):
            with closing(connect(self.path)) as connection:
                barrier.wait(timeout=5)
                return submit(connection,req)
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(compete, requests))
        self.assertCountEqual([r.get('code','OK') for r in results], ['OK','VERSION_CONFLICT'])
        self.assertEqual(section(show(self.db,self.case))['M'], '6000')
        self.assertEqual(len(Records(self.db,self.case).all('landings')), 1)

    def test_audit_identifies_changed_posting_and_immutable_handover(self):
        self.initial()
        self.call('drain.rain',rain='wet',start=0,end=1,I=120)
        self.call('drain.minute')
        handover = self.call('assure.handover')
        self.assertTrue(audit(self.db,self.case)['ok'])
        self.db.execute("UPDATE water SET data=json_set(data,'$.out_mm','99') WHERE section='S'")
        self.db.execute("UPDATE handovers SET data=json_set(data,'$.sections[0].state','OPEN')")
        result = audit(self.db,self.case)
        found = {(d['table'],d['section'],d['field'],tuple(d['credential'])) for d in result['differences']}
        self.assertIn(('water','S','data.out_mm',(1,'S')), found)
        self.assertIn(('handovers','S','data.sections.0.state',(handover['fact'],)), found)
        self.assertEqual(Records(self.db,self.case).all('water',section='S')[0]['out_mm'], '99')

    def test_cli_init_seed_write_show_audit_and_exit_codes(self):
        def cli(*args, code=0, parse=True):
            process = subprocess.run([sys.executable or str(Path(sysconfig.get_config_var('BINDIR')) / 'python3'),'-B','-m','touchdown_ledger','--db',str(self.path),*args],
                                     cwd=ROOT,capture_output=True,text=True,check=False)
            self.assertEqual(process.returncode,code,process.stdout+process.stderr)
            return json.loads(process.stdout) if parse else process.stdout
        self.assertIn('usage:',cli('--help',parse=False))
        self.assertEqual(cli('init')['schema_version'],1)
        cfg = fixture('deposit-ok')['seed']
        self.case = cfg['case']
        data = self.directory / 'input.json'
        data.write_text(json.dumps(cfg),encoding='utf-8')
        self.assertEqual(cli('seed','--file',str(data))['seq'],0)
        req = self.event('deposit.landing',aircraft='trainer',shift='cli',n=1)
        data.write_text(json.dumps(req),encoding='utf-8')
        self.assertEqual(cli('deposit','landing','--file',str(data))['details']['total_g'],'8000')
        self.assertEqual(cli('drain','show','--case',self.case)['ledger']['rain'],[])
        self.assertEqual(cli('assure','show','--case',self.case,'--at','0','0')['version'],0)
        self.assertEqual(cli('show','--case',self.case,'--at','0,5',code=2)['code'],'UNKNOWN_SNAPSHOT')
        self.assertTrue(cli('audit','--case',self.case)['ok'])
        self.db.execute("UPDATE sections SET data=json_set(data,'$.M','0') WHERE id='S'")
        self.assertEqual(cli('audit','--case',self.case,code=3)['code'],'AUDIT_DIFFERENCE')
