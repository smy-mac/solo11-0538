"""Calibration recalls: exact rational ranges, draft answers and impact analysis.

A recall targets one booked calibration fact.  The metrology office describes a
joint feasible range for the rational parameters ``a`` and ``b`` with finitely
many linear inequalities; the range must be non-empty, bounded and keep ``a``
positive.  Every measurement booked under the recalled calibration is rejudged
point by point as ``clip(a*r + b + (v-40)/1000 + (T-20)/1000, 0, 1)`` with the
lower of the two points, the measurement-time model value and the original
thresholds.  All arithmetic is exact over the rationals.
"""
from fractions import Fraction as F

from .inputs import require

# A constraint is a tuple (alpha, beta, gamma, strict) read as
# alpha*a + beta*b >= gamma, or alpha*a + beta*b > gamma when strict.
# Booked payloads keep their input shape {a, b, sense, bound}; the sense is
# folded into the tuple form here.
_SIGNS = {'>=': (1, False), '>': (1, True), '<=': (-1, False), '<': (-1, True)}


def _project(constraints, swap=False):
    """Fourier-Motzkin projection onto one axis, exact over the rationals.

    With ``swap`` false the result constrains ``a`` only (b eliminated);
    with ``swap`` true it constrains ``b``.  Returns triples
    (coefficient, bound, strict) read as coefficient*x >= bound.
    """
    rows = []
    for alpha, beta, gamma, strict in constraints:
        if swap:
            alpha, beta = beta, alpha
        rows.append((alpha, beta, gamma, strict))
    lower, upper, kept = [], [], []
    for alpha, beta, gamma, strict in rows:
        if beta > 0:
            lower.append((alpha, beta, gamma, strict))
        elif beta < 0:
            upper.append((alpha, beta, gamma, strict))
        else:
            kept.append((alpha, gamma, strict))
    for al, bl, gl, sl in lower:
        for au, bu, gu, su in upper:
            # (gl - al*a)/bl <= (gu - au*a)/bu with bl > 0 > bu.
            kept.append((bl*au - bu*al, bl*gu - bu*gl, sl or su))
    return kept


def _interval(constraints):
    """Feasible interval of a one-variable system, or None when empty.

    Returns (low, low_strict, high, high_strict); missing bounds are None.
    """
    low = high = None
    low_strict = high_strict = False
    for coefficient, bound, strict in constraints:
        if coefficient == 0:
            if bound < 0 or (bound == 0 and not strict):
                continue
            return None
        value = bound / coefficient
        if coefficient > 0:
            if low is None or value > low:
                low, low_strict = value, strict
            elif value == low:
                low_strict = low_strict or strict
        else:
            if high is None or value < high:
                high, high_strict = value, strict
            elif value == high:
                high_strict = high_strict or strict
    if low is not None and high is not None:
        if low > high or (low == high and (low_strict or high_strict)):
            return None
    return low, low_strict, high, high_strict


def _pick(interval):
    low, low_strict, high, high_strict = interval
    if low is None and high is None:
        return F(0)
    if low is None:
        return high - 1
    if high is None:
        return low + 1
    if low == high:
        return low
    return (low + high) / 2


def feasible(constraints):
    return _interval(_project(constraints)) is not None


def witness(constraints):
    """One exact rational point inside the range, or None when empty."""
    first = _interval(_project(constraints))
    if first is None:
        return None
    a = _pick(first)
    second = _interval([(beta, gamma - alpha*a, strict)
                        for alpha, beta, gamma, strict in constraints])
    return a, _pick(second)


def bounded(constraints):
    """Whether the range keeps both a and b within finite lower/upper bounds."""
    for swap in (False, True):
        interval = _interval(_project(constraints, swap=swap))
        if interval is None or interval[0] is None or interval[2] is None:
            return False
    return True


def _tuples(constraints):
    result = []
    for c in constraints:
        sign, strict = _SIGNS[c['sense']]
        result.append((sign*F(c['a']), sign*F(c['b']), sign*F(c['bound']), strict))
    return result


def answer_constraint(judgment, satisfied):
    """The constraint booked when a draft judgment is answered."""
    alpha, beta, gamma = F(judgment['a']), F(judgment['b']), F(judgment['bound'])
    if satisfied:
        return alpha, beta, gamma, False
    return -alpha, -beta, -gamma, True


def current_constraints(entry):
    """The recall range narrowed by every accepted draft answer."""
    constraints = _tuples(entry['constraints'])
    for name, answer in entry['answers'].items():
        constraints.append(answer_constraint(entry['drafts'][name], answer['satisfied']))
    return constraints


def for_calibration(store, calibration):
    rows = store.all('recalls', calibration=calibration)
    return rows[0] if rows else None


def _point_form(point):
    """y = a*r + b + correction as (r, correction) for one measured point."""
    correction = (F(point['v'])-40)/1000 + (F(point['T'])-20)/1000
    return F(point['r']), correction


def _ge(form, bound):
    r, correction = form
    return r, F(1), bound - correction, False


def _le(form, bound):
    r, correction = form
    return -r, F(-1), correction - bound, False


def _gt(form, bound):
    r, correction = form
    return r, F(1), bound - correction, True


def _lt(form, bound):
    r, correction = form
    return -r, F(-1), correction - bound, True


def _forms(measurement):
    points = measurement['points']
    return _point_form(points['A']), _point_form(points['B'])


def fail_conjunctions(measurement):
    """Linear conjunctions whose union is exactly the failing region."""
    P = F(measurement['P'])
    if P < F(1, 2):
        return [[]]
    ya, yb = _forms(measurement)
    conjunctions = [[_lt(ya, F(1, 2))], [_lt(yb, F(1, 2))]]
    high = P + F(1, 20)
    if high < 1:
        conjunctions.append([_gt(ya, high), _gt(yb, high)])
    low = P - F(1, 20)
    if low > 0:
        conjunctions.append([_lt(ya, low)])
        conjunctions.append([_lt(yb, low)])
    return conjunctions


def pass_conjunctions(measurement):
    """Linear conjunctions whose union is exactly the passing region."""
    P = F(measurement['P'])
    if P < F(1, 2):
        return []
    ya, yb = _forms(measurement)
    common = [_ge(ya, F(1, 2)), _ge(yb, F(1, 2))]
    low = P - F(1, 20)
    if low > 0:
        common += [_ge(ya, low), _ge(yb, low)]
    high = P + F(1, 20)
    if high >= 1:
        return [common]
    return [common + [_le(ya, high)], common + [_le(yb, high)]]


def verdict(constraints, measurement):
    """'qualified', 'unqualified' or 'uncertain' over the whole range."""
    can_fail = any(feasible(constraints + branch) for branch in fail_conjunctions(measurement))
    can_pass = any(feasible(constraints + branch) for branch in pass_conjunctions(measurement))
    if can_pass and not can_fail:
        return 'qualified'
    if can_fail and not can_pass:
        return 'unqualified'
    return 'uncertain'


def _fails_at(measurement, point):
    a, b = point
    values = []
    for form in _forms(measurement):
        r, correction = form
        values.append(min(F(1), max(F(0), r*a + b + correction)))
    X = min(values)
    P = F(measurement['P'])
    return P < F(1, 2) or X < F(1, 2) or abs(X-P) > F(1, 20)


def max_failures(constraints, measurements):
    """Most sections one parameter pair can fail, with a witnessing pair.

    ``measurements`` maps section ids to their stored measurement.  Returns
    (count, (a, b), [section]); the count is joint, never a per-section merge.
    """
    items = sorted(measurements.items())
    always, uncertain = [], []
    for key, measurement in items:
        can_pass = any(feasible(constraints + branch)
                       for branch in pass_conjunctions(measurement))
        can_fail = any(feasible(constraints + branch)
                       for branch in fail_conjunctions(measurement))
        if not can_pass:
            always.append(key)
        elif can_fail:
            uncertain.append((key, measurement))
    best = 0, []
    order = uncertain

    def search(index, booked, chosen):
        nonlocal best
        if chosen + len(order) - index <= best[0]:
            return
        if index == len(order):
            if chosen > best[0]:
                best = chosen, booked
            return
        key, measurement = order[index]
        for branch in fail_conjunctions(measurement):
            if feasible(constraints + booked + branch):
                search(index+1, booked + branch, chosen + 1)
        search(index+1, booked, chosen)

    search(0, [], 0)
    point = witness(constraints + best[1])
    failing = sorted(key for key, measurement in items
                     if _fails_at(measurement, point))
    return len(failing), point, failing


def issue(ctx, p):
    store = ctx.store
    calibration = store.get('calibrations', p['calibration'], 'UNKNOWN_CALIBRATION')
    require(for_calibration(store, calibration['id']) is None,
            'RECALL_EXISTS', calibration=calibration['id'])
    constraints = _tuples(p['constraints'])
    require(feasible(constraints), 'RECALL_RANGE_EMPTY')
    require(bounded(constraints), 'RECALL_RANGE_UNBOUNDED')
    require(not feasible(constraints + [(F(-1), F(0), F(0), False)]), 'RECALL_RANGE_A_POSITIVE')
    entry = dict(id=ctx.fact, calibration=calibration['id'], device=calibration['device'],
                 minute=ctx.minute, constraints=p['constraints'], drafts=p['drafts'],
                 answers={}, closed=False)
    store.insert('recalls', ctx.fact, entry, calibration=calibration['id'])
    for section in _measured_sections(store, calibration['id']):
        ctx.affect(section)
    return entry


def answer(ctx, p):
    store = ctx.store
    entry = store.get('recalls', p['recall'], 'UNKNOWN_RECALL')
    require(not entry['closed'], 'RECALL_CLOSED', recall=entry['id'])
    judgment = entry['drafts'].get(p['draft'])
    require(judgment is not None, 'UNKNOWN_DRAFT', draft=p['draft'])
    constraint = answer_constraint(judgment, p['satisfied'])
    require(feasible(current_constraints(entry) + [constraint]),
            'RECALL_ANSWER_CONTRADICTS', draft=p['draft'])
    entry['answers'][p['draft']] = dict(satisfied=p['satisfied'], fact=ctx.fact,
                                        minute=ctx.minute)
    entry['closed'] = True
    store.update('recalls', entry['id'], entry, calibration=entry['calibration'])
    for section in _measured_sections(store, entry['calibration']):
        ctx.affect(section)
    return dict(recall=entry['id'], calibration=entry['calibration'], draft=p['draft'],
                satisfied=p['satisfied'], constraint=dict(alpha=constraint[0], beta=constraint[1],
                                                          gamma=constraint[2], strict=constraint[3]),
                answers=entry['answers'], closed=True)


def _measured_sections(store, calibration):
    """Sections whose latest measurement was booked under the calibration."""
    found = []
    for s in store.sections():
        if s['measurement']:
            measurement = store.get('measurements', s['measurement'])
            if measurement['calibration'] == calibration:
                found.append(s['section'])
    return found


def _recall_sections(store, entry, minute):
    """Sections whose open qualification currently turns on the recall.

    Only measurements still meeting the work, surface, water and calibration
    conditions qualify; everything else is already ruled by assure.status.
    """
    from . import assure
    found = []
    for s in store.sections():
        if not s['measurement']:
            continue
        measurement = store.get('measurements', s['measurement'])
        if measurement['calibration'] != entry['calibration']:
            continue
        status = assure.status(store, s, minute)
        if status['reasons'] and status['reasons'] != ['RECALL_UNCERTAIN']:
            continue
        found.append((s, measurement, status))
    return found


def recommend(store, minute, policy='longest'):
    """Draft recommendations for every open recall of the case.

    For each draft and each possible answer consistent with the current range,
    report which currently uncertain sections the answer would rule; empty
    branches are omitted.  The default policy resolves the longest complete
    section first; ``count`` instead rules the most sections.
    """
    require(policy in ('longest', 'count'), 'INVALID_INPUT', policy=policy)
    lengths = {s['section']: s['end']-s['start'] for s in store.sections()}
    reports = []
    for entry in store.all('recalls'):
        report = dict(recall=entry['id'], calibration=entry['calibration'],
                      device=entry['device'], minute=entry['minute'],
                      closed=entry['closed'], answers=entry['answers'],
                      drafts=entry['drafts'])
        if not entry['closed']:
            constraints = current_constraints(entry)
            uncertain = [(s, m) for s, m, status in _recall_sections(store, entry, minute)
                         if status['reasons'] == ['RECALL_UNCERTAIN']]
            analyses = {}
            for name, judgment in sorted(entry['drafts'].items()):
                branches = {}
                for satisfied in (True, False):
                    narrowed = constraints + [answer_constraint(judgment, satisfied)]
                    if not feasible(narrowed):
                        continue
                    ruled = {}
                    for s, measurement in uncertain:
                        outcome = verdict(narrowed, measurement)
                        if outcome != 'uncertain':
                            ruled[s['section']] = 'open' if outcome == 'qualified' else 'blocked'
                    branches['satisfied' if satisfied else 'unsatisfied'] = ruled
                guaranteed = set.intersection(*(set(r) for r in branches.values())) if branches else set()
                analyses[name] = dict(judgment=judgment, branches=branches,
                                      guaranteed=sorted(guaranteed))
            report['analysis'] = analyses
            report['recommendation'] = _pick_draft(analyses, lengths, policy)
        reports.append(report)
    return reports


def _pick_draft(analyses, lengths, policy):
    candidates = []
    for name, analysis in analyses.items():
        guaranteed = analysis['guaranteed']
        if not guaranteed:
            continue
        longest = max(lengths[section] for section in guaranteed)
        rank = (longest, len(guaranteed)) if policy == 'longest' else (len(guaranteed), longest)
        candidates.append((rank, name))
    if not candidates:
        return None
    rank, name = sorted(candidates, key=lambda c: (-c[0][0], -c[0][1], c[1]))[0]
    return dict(draft=name, policy=policy,
                branches=analyses[name]['branches'], guaranteed=analyses[name]['guaranteed'])


def handover_analysis(store, snapshot):
    """Recall evidence attached to a historical handover query.

    For every recall, sections the handover released under the recalled
    calibration are rejudged under the current range; the maximum number of
    sections one shared parameter pair can fail comes with a witness.
    """
    reports = []
    for entry in store.all('recalls'):
        constraints = current_constraints(entry)
        measurements = {}
        verdicts = {}
        for s in snapshot['sections']:
            evidence = s.get('evidence', {})
            if s.get('state') != 'OPEN':
                continue
            if evidence.get('measurement_calibration') != entry['calibration']:
                continue
            measurement = store.get('measurements', evidence['measurement'])
            measurements[s['section']] = measurement
            verdicts[s['section']] = dict(verdict=verdict(constraints, measurement),
                                          measurement=evidence['measurement'])
        count, point, failing = max_failures(constraints, measurements)
        reports.append(dict(recall=entry['id'], calibration=entry['calibration'],
                            closed=entry['closed'], sections=verdicts,
                            max_failures=dict(count=count, sections=failing,
                                              parameters=dict(a=point[0], b=point[1]))))
    return reports
