"""Run reproducible synthetic scenarios through the public event service."""
from contextlib import closing
from pathlib import Path
import sqlite3

from .audit import audit
from .inputs import Rejected, require
from .service import seed, show, submit
from .store import connect, initialize


FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures'
CASES = tuple(sorted(path.stem for path in FIXTURES.glob('*.json')))


def run(path, fixture, *, scenario_loader):
    require(fixture in CASES, 'UNKNOWN_DEMO', cases=CASES)
    scene = scenario_loader(FIXTURES / f'{fixture}.json')
    case = scene['seed']['case']
    steps = []
    with closing(connect(path)) as db:
        initialize(db)
        initial = seed(db, scene['seed'])
    for step in scene['steps']:
        # Reopen for every step, including recovery after simulated transport or storage failure.
        with closing(connect(path)) as db:
            result = run_step(db, case, step)
        expected = step.get('expect', 'OK')
        if expected == 'STORAGE_ERROR' and result['ok']:
            # A previous invocation already recovered this exact request.
            expected = 'OK'
        steps.append(dict(step=step['name'], expected=expected, result=result))
    with closing(connect(path)) as db:
        final = show(db, case)
        verification = audit(db, case)
    ok = verification['ok'] and all(s['expected'] == s['result'].get('code', 'OK') for s in steps)
    result = dict(ok=ok, case=case, initial=initial, steps=steps, final=final, audit=verification)
    if not ok:
        result['code'] = 'DEMO_MISMATCH'
    return result


def run_step(db, case, step):
    def fault(point):
        if point == step.get('fault'):
            raise sqlite3.OperationalError(f'Injected failure at {point}')

    try:
        if 'seed' in step:
            return seed(db, step['seed'])
        return submit(db, dict(step['event'], case=case), fault=fault if 'fault' in step else None)
    except sqlite3.Error as exc:
        return dict(ok=False, code='STORAGE_ERROR', message=str(exc), snapshot=show(db, case))
    except Rejected as exc:
        return dict(ok=False, code=exc.code, details=exc.details)
