"""Exact input validation and stable request representations."""
import json
import re
from fractions import Fraction


class Rejected(Exception):
    def __init__(self, code, **details):
        self.code = code
        self.details = details
        super().__init__(code)


def require(condition, code='INVALID_INPUT', **details):
    if not condition:
        raise Rejected(code, **details)


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(',', ':'), default=encode)


def encode(value):
    if isinstance(value, Fraction):
        return str(value)
    raise TypeError(type(value))


def obj(value):
    require(isinstance(value, dict))
    return value


def fields(value, *names):
    require(set(obj(value)) == set(names), expected=list(names))
    return value


def identity(value):
    require(isinstance(value, str) and bool(value.strip()))
    return value


def number(value, low=0, high=None):
    require(type(value) is int or (isinstance(value, str) and bool(re.fullmatch(
        r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+|[0-9]+/[0-9]+)', value))))
    try:
        result = Fraction(value)
    except (ValueError, ZeroDivisionError, OverflowError):
        raise Rejected('INVALID_INPUT') from None
    require((low is None or result >= low) and (high is None or result <= high))
    return result


def integer(value, low=0, high=None):
    result = number(value, low, high)
    require(result.denominator == 1)
    return int(result)


def canonical_seed(raw):
    fields(raw, 'case', 'sections', 'devices', 'aircraft')
    require(isinstance(raw['sections'], list) and 2 <= len(raw['sections']) <= 20)
    sections = []
    for row in raw['sections']:
        fields(row, 'section', 'start', 'end', 'width', 'M', 'W', 'D', 's', 'g', 'b')
        start = integer(row['start'])
        sections.append(dict(section=identity(row['section']), start=start,
                             end=integer(row['end'], start+1), width=integer(row['width'], 1, 100),
                             **{k: number(row[k], 0, hi) for k, hi in
                                zip(('M', 'W', 'D', 's', 'g', 'b'), (None, 5, 1, 3, 2, 1))}))
    sections.sort(key=lambda row: row['start'])
    names = {row['section'] for row in sections}
    require(len(names) == len(sections))
    end = 0
    for row in sections:
        require(row['start'] == end)
        end = row['end']
    devices = raw['devices']
    require(isinstance(devices, list) and bool(devices))
    devices = sorted(map(identity, devices))
    require(len(set(devices)) == len(devices))
    aircraft = obj(raw['aircraft'])
    require(bool(aircraft))
    models = {}
    for name, model in aircraft.items():
        fields(model, 'q', 'p')
        q = number(model['q'], 0, 1000000)
        require(q > 0)
        require(set(obj(model['p'])) == names, 'INVALID_DISTRIBUTION')
        p = {key: number(val, 0, 1) for key, val in model['p'].items()}
        require(sum(p.values()) == 1, 'INVALID_DISTRIBUTION')
        models[identity(name)] = dict(q=q, p=p)
    return dict(case=identity(raw['case']), sections=sections, devices=devices, aircraft=models)


# Field kinds keep numeric normalization independent of the treatment of textual IDs.
SCHEMAS = {
    'landing': {'aircraft': identity, 'shift': identity, 'n': (integer, 1, 1000)},
    'rain': {'rain': identity, 'start': (integer, 0, None), 'end': (integer, 0, None),
             'I': (number, 0, 300)},
    'minute': {},
    'inspect': {'section': identity, 'b': (number, 0, 1), 'source': identity},
    'clear': {'section': identity, 'delta': (number, 0, None), 'source': identity},
    'audit_open': {'audit': identity, 'policy': identity},
    'gauge': {'gauge': identity, 'section': identity, 'minute': (integer, 0, None),
              'W': (number, 0, 5)},
    'settle': {'audit': identity},
    'calibrate': {'device': identity, 'z': (number, 0, 1), 'u': (number, 0, 1)},
    'measure': {'section': identity, 'device': identity},
    'close': {'section': identity, 'work': identity},
    'strip': {'work': identity, 'a': (number, 0, None), 'method': identity},
    'finish': {'work': identity},
    'handover': {},
}


POINT = {'r': (number, 0, 1), 'v': (number, 30, 50), 'T': (number, 0, 40)}


def parse_fields(raw, schema, bounds):
    result = {}
    for key, spec in schema.items():
        if isinstance(spec, tuple):
            parser, low, high = spec
            result[key] = parser(raw[key], low if bounds else None, high if bounds else None)
        else:
            result[key] = spec(raw[key])
    return result


def payload(action, raw, *, bounds=True):
    schema = SCHEMAS[action]
    names = list(schema) + (['points'] if action == 'measure' else []) \
        + (['sections', 'sets'] if action == 'audit_open' else [])
    fields(raw, *names)
    result = parse_fields(raw, schema, bounds)
    if action == 'measure':
        points = obj(raw['points'])
        if bounds:
            require(set(points) == {'A', 'B'}, 'MEASUREMENT_COVERAGE')
        result['points'] = {}
        for name, point in points.items():
            fields(point, *POINT)
            result['points'][name] = parse_fields(point, POINT, bounds)
    if action == 'audit_open':
        sections = raw['sections']
        require(isinstance(sections, list) and bool(sections), 'INVALID_INPUT')
        result['sections'] = [identity(name) for name in sections]
        sets = raw['sets']
        require(isinstance(sets, list) and bool(sets), 'INVALID_INPUT')
        normalized = []
        for row in sets:
            require(isinstance(row, dict), 'INVALID_INPUT')
            normalized.append({identity(key): number(val, 0 if bounds else None,
                                                   1 if bounds else None)
                               for key, val in row.items()})
        result['sets'] = normalized
    return result
