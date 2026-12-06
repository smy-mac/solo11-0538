"""Rebuild the case from initial conditions and accepted source events in isolation."""
from contextlib import closing
from json import loads

from .inputs import Rejected
from .service import seed, submit, TABLES
from .store import connect, guarded_case, initialize, transact


TABLE_KEYS = dict(cases=('id',), events=('id',), sections=('id',), deposits=('id', 'section'),
                  adjustments=('id', 'section'), water=('id', 'section'),
                  snapshots=('minute', 'seq'))
STRUCTURED = {'data', 'original', 'result', 'seed'}
MISSING = object()


def rows(db, table, case):
    col = 'id' if table == 'cases' else 'case_id'
    keys = TABLE_KEYS.get(table, ('id',))
    return {tuple(row[key] for key in keys): {k: loads(value) if k in STRUCTURED else value
                                             for k, value in dict(row).items()}
            for row in db.execute(f'SELECT * FROM {table} WHERE {col}=?', (case,))}


def differences(expected, actual, path=(), section=None):
    if isinstance(expected, dict) and isinstance(actual, dict):
        section = expected.get('section', actual.get('section', section))
        for key in sorted(expected.keys() | actual.keys()):
            yield from differences(expected.get(key, MISSING), actual.get(key, MISSING),
                                   (*path, key), section)
    elif isinstance(expected, list) and isinstance(actual, list):
        for index in range(max(len(expected), len(actual))):
            yield from differences(expected[index] if index < len(expected) else MISSING,
                                   actual[index] if index < len(actual) else MISSING,
                                   (*path, str(index)), section)
    elif expected != actual or type(expected) is not type(actual):
        yield dict(section=section, field='.'.join(path) or 'row',
                   expected=None if expected is MISSING else expected,
                   actual=None if actual is MISSING else actual,
                   missing='actual' if actual is MISSING else 'expected' if expected is MISSING else None)


def audit(db, case):
    anomalies = []
    count = 0
    with transact(db, write=False), closing(connect(':memory:')) as rebuilt:
        case_row = guarded_case(db, case)
        initialize(rebuilt)
        try:
            seed(rebuilt, loads(case_row['seed']))
        except (Rejected, ValueError) as exc:
            return dict(ok=False, case=case, code='AUDIT_DIFFERENCE', events=0,
                        differences=[dict(table='cases', field='seed', credential=[case],
                                          section=None, error=str(exc))])
        source = db.execute('SELECT * FROM events WHERE case_id=? ORDER BY version', (case,))
        for event in source:
            count += 1
            try:
                req = dict(loads(event['original']), case=case, fact=event['id'],
                           request=event['accepted_request'], version=count-1)
                result = submit(rebuilt, req)
                if not result['ok']:
                    raise Rejected(result['code'])
            except (Rejected, ValueError, TypeError) as exc:
                anomalies.append(dict(table='events', credential=[event['id']], section=None,
                                      field='original', error=str(exc)))
                break
        tables = ('cases', 'events', 'snapshots', 'sections', *(t for group in TABLES.values() for t in group))
        for table in tables:
            try:
                expected, actual = rows(rebuilt, table, case), rows(db, table, case)
            except ValueError as exc:
                anomalies.append(dict(table=table, field='json', section=None, credential=[], error=str(exc)))
                continue
            for key in sorted(expected.keys() | actual.keys()):
                left, right = expected.get(key, MISSING), actual.get(key, MISSING)
                row = left if left is not MISSING else right
                data = row.get('data')
                section = key[0] if table == 'sections' else row.get('section')
                if section is None and isinstance(data, dict):
                    section = data.get('section')
                for diff in differences(left, right, section=section):
                    anomalies.append(dict(diff, table=table, credential=list(key)))
        # A successful transport replay must still point at the original business receipt.
        events = rows(rebuilt, 'events', case)
        seen = set()
        for row in db.execute('SELECT * FROM receipts WHERE case_id=?', (case,)):
            seen.add(row['id'])
            try:
                receipt = loads(row['result'])
                if not receipt['ok']:
                    continue
                request = loads(row['original'])
                event = events.get((request['fact'],), {})
                for diff in differences(event.get('result', MISSING), receipt):
                    anomalies.append(dict(diff, table='receipts', credential=[row['id']]))
            except (ValueError, KeyError, TypeError) as exc:
                anomalies.append(dict(table='receipts', field='result', section=None,
                                      credential=[row['id']], error=str(exc)))
        for event in events.values():
            request = event['accepted_request']
            if request not in seen:
                anomalies.append(dict(table='receipts', credential=[request], section=None,
                                      field='row', missing='actual'))
    result = dict(ok=not anomalies, case=case, events=count, differences=anomalies)
    if anomalies:
        result['code'] = 'AUDIT_DIFFERENCE'
    return result
