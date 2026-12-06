"""SQLite transaction and case-scoped storage primitives."""
from contextlib import contextmanager
from json import loads
from pathlib import Path
import sqlite3

from .inputs import dump, require


def connect(path, *, uri=False):
    db = sqlite3.connect(path, isolation_level=None, timeout=5, uri=uri)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


@contextmanager
def transact(db, write=True):
    db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def initialize(db):
    with transact(db):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        require(version in (0, 1), 'SCHEMA_VERSION', version=version)
        if version == 0:
            schema = Path(__file__).with_name('schema.sql').read_text()
            for statement in schema.split(';'):
                if statement.strip():
                    db.execute(statement)
            db.execute('PRAGMA user_version=1')
        else:
            # Ledgers booked before recalls existed keep their version; the
            # table is added in place so un-recalled cases transact as usual.
            db.execute('CREATE TABLE IF NOT EXISTS recalls ('
                       'case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, '
                       'calibration TEXT NOT NULL, data TEXT NOT NULL, '
                       'PRIMARY KEY(case_id,id), '
                       'FOREIGN KEY(case_id,calibration) REFERENCES calibrations(case_id,id))')
    return dict(ok=True, schema_version=1)


def guarded_case(db, case):
    require(db.execute('PRAGMA user_version').fetchone()[0] == 1, 'SCHEMA_VERSION')
    row = db.execute('SELECT * FROM cases WHERE id=?', (case,)).fetchone()
    require(row is not None, 'UNKNOWN_CASE', case=case)
    return row


class Records:
    """All table names and selector columns below come from application code."""
    def __init__(self, db, case):
        self.db = db
        self.case = case

    def insert(self, table, key, data, **links):
        columns = ','.join(('case_id', 'id', 'data', *links))
        placeholders = ','.join('?' for _ in range(3 + len(links)))
        self.db.execute(f'INSERT INTO {table} ({columns}) VALUES ({placeholders})',
                        (self.case, key, dump(data), *links.values()))

    def update(self, table, key, data, **links):
        columns = ','.join(['data=?', *(f'{col}=?' for col in links)])
        self.db.execute(f'UPDATE {table} SET {columns} WHERE case_id=? AND id=?',
                        (dump(data), *links.values(), self.case, key))

    def get(self, table, key, error=None):
        row = self.db.execute(f'SELECT data FROM {table} WHERE case_id=? AND id=?',
                              (self.case, key)).fetchone()
        if error:
            require(row is not None, error, id=key)
        return loads(row['data']) if row else None

    def all(self, table, **selectors):
        where = ''.join(f' AND {col}=?' for col in selectors)
        rows = self.db.execute(f'SELECT data FROM {table} WHERE case_id=?{where} ORDER BY id',
                               (self.case, *selectors.values()))
        return [loads(row['data']) for row in rows]

    def sections(self):
        return sorted(self.all('sections'), key=lambda section: section['start'])
