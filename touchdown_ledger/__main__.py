"""Command-line entry point for the offline ledger."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .audit import audit
from .demo import CASES, run
from .inputs import Rejected, dump, integer, obj, require
from .service import ACTIONS, seed, show, submit
from .store import connect, initialize


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected('INVALID_ARGUMENTS', message=message)


def read_json(path):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), 'DUPLICATE_JSON_KEY')
        return result

    def invalid(token):
        raise Rejected('INVALID_JSON_NUMBER', token=token)

    try:
        text = Path(path).read_text(encoding='utf-8')
        return obj(json.loads(text, object_pairs_hook=pairs, parse_constant=invalid))
    except (OSError, ValueError) as exc:
        raise Rejected('INVALID_FILE', path=str(path), message=str(exc)) from None


def query_options(parser):
    parser.add_argument('--case', required=True, help='演练案 ID')
    parser.add_argument('--at', nargs='+', metavar='MINUTE,SEQ', help='历史坐标，例如 0,0 或 0 0')
    parser.add_argument('--request', help='查询请求回执，包括拒绝回执')


def parser():
    root = Parser(description='触地区交班簿 · 合成离线演练')
    root.add_argument('--db', required=True, help='SQLite 路径')
    commands = root.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='初始化版本化数据库')
    commands.add_parser('seed', help='登记期初').add_argument('--file', required=True)
    query_options(commands.add_parser('show', help='查询整跑道快照'))
    commands.add_parser('audit', help='从原始事件重算').add_argument('--case', required=True)
    commands.add_parser('demo', help='运行合成演示').add_argument('--case', required=True, choices=CASES)
    for domain, actions in ACTIONS.items():
        group = commands.add_parser(domain).add_subparsers(dest='action', required=True)
        query_options(group.add_parser('show'))
        for action in actions:
            group.add_parser(action).add_argument('--file', required=True)
    return root


def coordinates(raw):
    if raw is None:
        return None
    parts = raw[0].split(',') if len(raw) == 1 else raw
    require(len(parts) == 2, 'INVALID_ARGUMENTS')
    return tuple(map(integer, parts))


def dispatch(args):
    if args.command == 'demo':
        return run(args.db, args.case, scenario_loader=read_json)
    # Opening read-only commands in URI mode prevents creating an empty file on a typo.
    read_only = args.command in ('audit', 'show') or getattr(args, 'action', None) == 'show'
    if read_only and args.db != ':memory:':
        db = connect(Path(args.db).resolve().as_uri()+'?mode=ro', uri=True)
    else:
        db = connect(args.db)
    with closing(db):
        if args.command == 'init':
            return initialize(db)
        if args.command == 'seed':
            return seed(db, read_json(args.file))
        if args.command == 'audit':
            return audit(db, args.case)
        if read_only:
            domain = args.command if args.command in ACTIONS else None
            return show(db, args.case, at=coordinates(args.at), domain=domain, request=args.request)
        return submit(db, read_json(args.file), f'{args.command}.{args.action}')


def main(argv=None):
    try:
        result = dispatch(parser().parse_args(argv))
    except Rejected as exc:
        result = dict(ok=False, code=exc.code, details=exc.details)
    except (sqlite3.Error, OSError) as exc:
        result = dict(ok=False, code='STORAGE_ERROR', message=str(exc))
    print(dump(result))
    if result['ok']:
        return 0
    return 3 if result['code'] in ('STORAGE_ERROR', 'AUDIT_DIFFERENCE', 'DEMO_MISMATCH') else 2


if __name__ == '__main__':
    raise SystemExit(main())
