"""Public write service, idempotency protocol and historical reads."""
from dataclasses import dataclass, field
from json import loads

from . import assure, clearance, deposit, drain
from .inputs import (Rejected, canonical_seed, dump, fields, identity, integer, payload,
                     require)
from .store import Records, guarded_case, transact


ACTIONS = {
    'deposit': {'landing': deposit.landing},
    'drain': {'rain': drain.rain, 'minute': drain.minute, 'inspect': drain.inspect, 'clear': drain.clear},
    'assure': {'calibrate': assure.calibrate, 'measure': assure.measure, 'close': assure.close,
               'strip': assure.strip, 'finish': assure.finish, 'handover': assure.handover},
    'clearance': {'book': clearance.book, 'issue': clearance.issue},
}
HANDLERS = {f'{domain}.{name}': func for domain, actions in ACTIONS.items() for name, func in actions.items()}
TABLES = {
    'deposit': ('aircraft', 'landings', 'deposits'),
    'drain': ('rain', 'grooves', 'minutes', 'water'),
    'assure': ('devices', 'calibrations', 'orders', 'strips', 'measurements', 'handovers'),
    'clearance': ('reservations', 'clearances'),
}


@dataclass
class EventContext:
    store: Records
    case_row: object
    fact: str
    minute: int
    seq: int
    version: int
    fault: object = None
    affected: set = field(default_factory=set)

    def affect(self, section):
        self.affected.add(section)


def save_snapshot(db, snapshot):
    db.execute('INSERT INTO snapshots VALUES (?,?,?,?)',
               (snapshot['case'], snapshot['minute'], snapshot['seq'], dump(snapshot)))


def seed(db, raw):
    config = canonical_seed(raw)
    case = config['case']
    canonical = dump(config)
    with transact(db):
        require(db.execute('PRAGMA user_version').fetchone()[0] == 1, 'SCHEMA_VERSION')
        existing = db.execute('SELECT seed FROM cases WHERE id=?', (case,)).fetchone()
        if existing:
            require(existing['seed'] == canonical, 'SEED_CONFLICT', case=case)
        else:
            db.execute('INSERT INTO cases VALUES (?,?,0,0,0,?)', (case, canonical, '0'))
            store = Records(db, case)
            for s in config['sections']:
                section = dict(s, A=(s['end']-s['start'])*s['width'], surface_gen=0,
                               water_gen=0, groove_version=0, surface_fact=None,
                               water_fact=None, groove_fact=None, work=None, measurement=None)
                store.insert('sections', s['section'], section)
            for key, model in config['aircraft'].items():
                store.insert('aircraft', key, model)
            for key in config['devices']:
                store.insert('devices', key, dict(generation=0, calibration=None))
            save_snapshot(db, assure.snapshot(store, 0, 0, 0))
        initial = read_snapshot(db, case, (0, 0))
    return dict(ok=True, **initial)


def prepare(raw, command):
    fields(raw, 'case', 'request', 'fact', 'action', 'minute', 'version', 'payload')
    require(raw['action'] in HANDLERS if isinstance(raw['action'], str) else False, 'UNKNOWN_ACTION')
    require(command is None or raw['action'] == command, 'ACTION_MISMATCH')
    return dict(raw, fact=identity(raw['fact']), minute=integer(raw['minute']),
                version=integer(raw['version']), payload=payload(raw['action'].split('.')[1], raw['payload'], bounds=False))


def reject(row, exc, request):
    return dict(ok=False, case=row['id'], minute=row['minute'], seq=row['seq'], version=row['version'],
                request=request, affected=[], states={}, reasons=[exc.code], code=exc.code, details=exc.details)


def submit(db, raw, command=None, fault=None):
    """An optional internal failpoint raises a storage error before or after commit."""
    require(isinstance(raw, dict))
    case, request = identity(raw.get('case')), identity(raw.get('request'))
    invalid = None
    try:
        normalized = prepare(raw, command)
    except Rejected as exc:
        invalid = exc
        normalized = raw
    try:
        representation = dump(normalized)
    except (ValueError, TypeError):
        raise Rejected('INVALID_INPUT') from None
    accepted_now = False
    with transact(db):
        row = guarded_case(db, case)
        prior = db.execute('SELECT original,result FROM receipts WHERE case_id=? AND id=?',
                           (case, request)).fetchone()
        if prior:
            # A mismatched command route never replays an accepted request.
            if invalid and invalid.code == 'ACTION_MISMATCH':
                return loads(dump(reject(row, invalid, request)))
            if prior['original'] != representation:
                return reject(row, Rejected('REQUEST_CONFLICT'), request)
            return loads(prior['result'])
        db.execute('SAVEPOINT business')
        try:
            if invalid:
                fact = raw.get('fact')
                if invalid.code != 'ACTION_MISMATCH' and isinstance(fact, str):
                    existing = db.execute('SELECT id FROM events WHERE case_id=? AND id=?',
                                          (case, fact)).fetchone()
                    require(existing is None, 'FACT_CONFLICT', fact=fact)
                raise invalid
            result, accepted_now = apply(db, row, normalized, fault)
        except Rejected as exc:
            db.execute('ROLLBACK TO business')
            result = reject(row, exc, request)
        db.execute('RELEASE business')
        db.execute('INSERT INTO receipts VALUES (?,?,?,?)', (case, request, representation, dump(result)))
    if accepted_now and fault:
        fault('after_commit')
    return loads(dump(result))


def apply(db, row, req, fault):
    case, fact, action = req['case'], req['fact'], req['action']
    original = {k: req[k] for k in ('action', 'minute', 'payload')}
    prior = db.execute('SELECT original,result FROM events WHERE case_id=? AND id=?',
                       (case, fact)).fetchone()
    if prior:
        require(prior['original'] == dump(original), 'FACT_CONFLICT', fact=fact)
        return loads(prior['result']), False
    require(row['version'] == req['version'], 'VERSION_CONFLICT', expected=req['version'])
    advance = action == 'drain.minute'
    minute = row['minute'] + int(advance)
    require(req['minute'] == minute, 'MINUTE_CONFLICT', expected=minute)
    seq, version = (1 if advance else row['seq']+1), row['version']+1
    ctx = EventContext(Records(db, case), row, fact, minute, seq, version, fault)
    validated = payload(action.split('.')[1], loads(dump(req['payload'])))
    details = HANDLERS[action](ctx, validated)
    if action == 'drain.minute':
        # Closing a book advances the clock; reservations past their last
        # allowed minute expire inside the same accepted event so replay and
        # audit reproduce the state transition.
        details['reservations_expired'] = clearance.expire_due(ctx)['expired']
    snap = assure.snapshot(ctx.store, minute, seq, version)
    states = {s['section']: {k: s[k] for k in ('state', 'reasons', 'evidence')}
              for s in snap['sections'] if s['section'] in ctx.affected}
    result = dict(ok=True, case=case, fact=fact, action=action, minute=minute, seq=seq,
                  version=version, affected=list(states), states=states, details=details,
                  reasons=details.get('reasons', []))
    db.execute('UPDATE cases SET minute=?,seq=?,version=? WHERE id=?', (minute, seq, version, case))
    db.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?)',
               (case, fact, version, minute, seq, dump(original), dump(result), req['request']))
    save_snapshot(db, snap)
    return result, True


def read_snapshot(db, case, at=None):
    row = guarded_case(db, case)
    minute, seq = (row['minute'], row['seq']) if at is None else tuple(map(integer, at))
    require((minute, seq) <= (row['minute'], row['seq']) and seq <= row['version'],
            'UNKNOWN_SNAPSHOT', minute=minute, seq=seq)
    found = db.execute('SELECT data FROM snapshots WHERE case_id=? AND minute=? AND seq=?',
                       (case, minute, seq)).fetchone()
    require(found is not None, 'UNKNOWN_SNAPSHOT', minute=minute, seq=seq)
    return loads(found['data'])


def show(db, case, at=None, domain=None, request=None):
    with transact(db, write=False):
        result = dict(ok=True, **read_snapshot(db, case, at))
        if request is not None:
            row = db.execute('SELECT result FROM receipts WHERE case_id=? AND id=?',
                             (case, request)).fetchone()
            require(row is not None, 'UNKNOWN_REQUEST', request=request)
            result['receipt'] = loads(row['result'])
        if domain and at is None:
            store = Records(db, case)
            result['ledger'] = {}
            for table in TABLES[domain]:
                if table in ('devices', 'aircraft'):
                    rows = db.execute(f'SELECT id,data FROM {table} WHERE case_id=? ORDER BY id', (case,))
                    result['ledger'][table] = {row['id']: loads(row['data']) for row in rows}
                else:
                    result['ledger'][table] = store.all(table)
            if domain == 'clearance':
                result['clearance'] = clearance.overview(store, result['minute'])
        return result
