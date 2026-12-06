"""Frozen precipitation intervals, groove provenance, minute water balance and gauge audits."""
from json import loads
from fractions import Fraction as F

from .inputs import require

# A gauge audit observes at most three closing minutes after it is opened.
OBSERVATION_LIMIT = 3
# A reading for minute m may arrive while closing m or during the next minute.
GAUGE_LAG = 1
# Chosen evidence policies for handing water continuity to the next shift.
POLICIES = ('trajectory', 'coverage')


def balance(before, incoming, section):
    """Settle one section for one minute under the fixed five-millimetre cap."""
    capacity = F(section['s']) * F(section['g']) * (1-F(section['b']))
    out = min(before+incoming, capacity)
    spill = max(F(0), before+incoming-out-5)
    after = before+incoming-out-spill
    if not (0 <= after <= 5 and before+incoming == out+spill+after):
        raise ArithmeticError('Invalid minute water balance')
    return capacity, out, spill, after


def open_audit(store):
    for row in store.all('audits'):
        if row['state'] == 'OPEN':
            return row
    return None


def paths_at(store, audit_id, minute):
    return [row for row in store.all('audit_paths', audit=audit_id)
            if row['minute'] == minute]


def rain(ctx, p):
    require(p['start'] >= ctx.minute and 1 <= p['end'] - p['start'] <= 1440, 'RAIN_INTERVAL')
    store = ctx.store
    require(store.get('rain', p['rain']) is None, 'RAIN_ID_EXISTS')
    require(not any(row['start'] < p['end'] and p['start'] < row['end']
                    for row in store.all('rain')), 'RAIN_OVERLAP')
    entry = dict(p, fact=ctx.fact)
    store.insert('rain', p['rain'], entry)
    return entry


def project_audit(store, audit, minute, intensity, rain_id):
    """Advance every surviving explanation through the minute just closed."""
    observed = [row['minute'] for row in store.all('minutes')]
    index = len([m for m in observed if m > audit['opened_minute']]) + 1
    previous = {row['path']: row for row in store.all('audit_paths', audit=audit['audit'])
                if row['alive'] and row['minute'] == minute-1}
    for path_id in sorted(audit['alive']):
        candidate = audit['sets'][path_id]
        depths = {key: previous[path_id]['after_mm'][key] for key in audit['sections']} \
            if previous else dict(audit['open_W'])
        lines = {}
        for key in audit['sections']:
            section = store.get('sections', key)
            probe = dict(section, b=candidate[key])
            before = F(depths[key])
            capacity, out, spill, after = balance(before, intensity/60, probe)
            lines[key] = dict(section=key, minute=minute, rain=rain_id, b=candidate[key],
                              before_mm=before, in_mm=intensity/60, capacity_mm=capacity,
                              out_mm=out, spill_mm=spill, after_mm=after,
                              pending=True, projected=True)
        store.insert('audit_paths', f'{audit["audit"]}#m{minute}#{path_id}',
                     dict(audit=audit['audit'], path=path_id, minute=minute,
                          observed_index=index, b=candidate,
                          after_mm={key: lines[key]['after_mm'] for key in lines},
                          postings=lines, alive=True),
                     audit=audit['audit'])


def minute(ctx, p):
    store = ctx.store
    start = ctx.minute-1
    covering = [row for row in store.all('rain') if row['start'] <= start < row['end']]
    require(len(covering) == 1, 'RAIN_GAP', interval=[start, ctx.minute])
    rain = covering[0]
    intensity = F(rain['I'])
    wet_start = intensity > 0 and F(ctx.case_row['last_rain']) == 0
    entry = dict(minute=ctx.minute, start=start, rain=rain['rain'], I=intensity,
                 wet_start=wet_start, fact=ctx.fact)
    store.insert('minutes', ctx.minute, entry, rain=rain['rain'])
    audit = open_audit(store)
    disputed = set(audit['sections']) if audit else set()
    observed_count = len([row for row in store.all('minutes')
                          if audit and row['minute'] > audit['opened_minute']])
    within_audit = audit is not None and observed_count <= OBSERVATION_LIMIT
    lines = []
    for s in store.sections():
        key = s['section']
        before = F(s['W'])
        incoming = intensity / 60
        capacity, out, spill, after = balance(before, incoming, s)
        if after != before or wet_start:
            s.update(water_gen=s['water_gen']+1, water_fact=ctx.fact)
        s['W'] = after
        store.update('sections', key, s)
        line = dict(section=key, minute=ctx.minute, rain=rain['rain'], fact=ctx.fact,
                    groove_version=s['groove_version'], groove_fact=s['groove_fact'], b=s['b'],
                    before_mm=before, in_mm=incoming, capacity_mm=capacity, out_mm=out,
                    spill_mm=spill, after_mm=after, water_gen=s['water_gen'],
                    pending=key in disputed, projected=False)
        store.insert('water', ctx.minute, line, section=key)
        lines.append(line)
        ctx.affect(key)
        if len(lines) == 1 and ctx.fault:
            ctx.fault('after_first_water')
    if within_audit:
        project_audit(store, audit, ctx.minute, intensity, rain['rain'])
    store.db.execute('UPDATE cases SET last_rain=? WHERE id=?', (str(intensity), store.case))
    return dict(entry, postings=lines)


def change_groove(ctx, p, clearing):
    store = ctx.store
    key = p['section']
    s = store.get('sections', key, 'UNKNOWN_SECTION')
    audit = open_audit(store)
    require(audit is None or key not in audit['sections'], 'AUDIT_SECTION_LOCKED',
            audit=audit['audit'] if audit else None)
    before = F(s['b'])
    if clearing:
        require(0 < p['delta'] <= before, 'CLEAR_AMOUNT', b=before)
        after = before-p['delta']
    else:
        after = p['b']
    if after != before:
        s.update(b=after, groove_version=s['groove_version']+1, groove_fact=ctx.fact,
                 water_gen=s['water_gen']+1, water_fact=ctx.fact)
        store.update('sections', key, s)
    ctx.affect(key)
    entry = dict(section=key, before=before, after=after, source=p['source'], fact=ctx.fact,
                 minute=ctx.minute, groove_version=s['groove_version'], water_gen=s['water_gen'],
                 action='clear' if clearing else 'inspect', W=s['W'])
    store.insert('grooves', ctx.fact, entry, section=key)
    return entry


def inspect(ctx, p):
    return change_groove(ctx, p, False)


def clear(ctx, p):
    return change_groove(ctx, p, True)


def audit_open(ctx, p):
    store = ctx.store
    require(open_audit(store) is None, 'AUDIT_OPEN_EXISTS')
    names = p['sections']
    require(2 <= len(names) <= 4, 'AUDIT_SECTION_RANGE')
    require(len(names) == len(set(names)), 'AUDIT_SECTION_RANGE')
    for name in names:
        store.get('sections', name, 'UNKNOWN_SECTION')
    require(p['policy'] in POLICIES, 'AUDIT_POLICY', policy=p['policy'])
    require(2 <= len(p['sets']) <= 8, 'AUDIT_SET_LIMIT')
    named = {}
    for pos, candidate in enumerate(p['sets']):
        require(set(candidate) == set(names), 'AUDIT_SET_SECTIONS')
        path_id = f'p{pos}'
        named[path_id] = {key: F(candidate[key]) for key in names}
    require(len({tuple(row[key] for key in names) for row in named.values()}) == len(named),
            'AUDIT_DUPLICATE_SET')
    require(store.get('audits', p['audit']) is None, 'AUDIT_ID_EXISTS')
    open_W = {key: F(store.get('sections', key)['W']) for key in names}
    open_b = {key: F(store.get('sections', key)['b']) for key in names}
    entry = dict(audit=p['audit'], id=p['audit'], opened_fact=ctx.fact, opened_minute=ctx.minute,
                 sections=names, sets=named, policy=p['policy'], state='OPEN',
                 alive=sorted(named), eliminated=[], open_W=open_W, open_b=open_b,
                 observed_minutes=[], settle_fact=None, settled_minute=None)
    store.insert('audits', p['audit'], entry)
    for key in names:
        ctx.affect(key)
    return entry


def gauge(ctx, p):
    store = ctx.store
    audit = open_audit(store)
    require(audit is not None, 'AUDIT_NOT_OPEN')
    key, observed = p['section'], p['minute']
    require(key in audit['sections'], 'UNKNOWN_SECTION')
    require(store.get('gauges', p['gauge']) is None, 'GAUGE_ID_EXISTS')
    require(not any(row['section'] == key and row['observed_minute'] == observed
                    for row in store.all('gauges')), 'GAUGE_DUPLICATE',
            section=key, minute=observed)
    require(audit['opened_minute'] < observed <= audit['opened_minute'] + OBSERVATION_LIMIT,
            'GAUGE_WINDOW', opened=audit['opened_minute'], limit=OBSERVATION_LIMIT)
    require(observed <= ctx.minute <= observed + GAUGE_LAG, 'GAUGE_WINDOW',
            observed=observed, now=ctx.minute)
    projected = [row for row in paths_at(store, audit['audit'], observed) if row['alive']]
    require(bool(projected), 'AUDIT_NO_CANDIDATE', audit=audit['audit'])
    reading = F(p['W'])
    matches, contradicted = [], []
    for row in projected:
        if F(row['after_mm'][key]) == reading:
            matches.append(row['path'])
        else:
            contradicted.append(row['path'])
    # A reading that rules out the final surviving explanation is refused outright.
    require(bool(matches), 'GAUGE_CONTRADICTION', section=key, minute=observed,
            W=reading, candidates={path: row['after_mm'][key]
                                   for path, row in ((r['path'], r) for r in projected)})
    entry = dict(gauge=p['gauge'], id=p['gauge'], section=key, observed_minute=observed,
                 received_minute=ctx.minute, W=p['W'], fact=ctx.fact, audit=audit['audit'],
                 matched=matches, contradicted=contradicted)
    store.insert('gauges', p['gauge'], entry, section=key)
    for row in store.all('audit_paths', audit=audit['audit']):
        if row['minute'] == observed and row['path'] in contradicted:
            row['alive'] = False
            row['eliminated_by'] = p['gauge']
            store.update('audit_paths',
                         f'{audit["audit"]}#m{observed}#{row["path"]}', row,
                         audit=audit['audit'])
    if contradicted:
        audit['alive'] = [path for path in audit['alive'] if path not in contradicted]
        audit['eliminated'] = sorted(set(audit['eliminated']) | set(contradicted))
        store.update('audits', audit['audit'], audit)
    ctx.affect(key)
    return entry


def settle(ctx, p):
    store = ctx.store
    audit = store.get('audits', p['audit'], 'UNKNOWN_AUDIT')
    require(audit['state'] == 'OPEN', 'AUDIT_NOT_OPEN', audit=p['audit'])
    observed = sorted({row['minute'] for row in store.all('audit_paths', audit=p['audit'])})
    require(bool(observed), 'AUDIT_NO_EVIDENCE', audit=p['audit'])
    gauges = store.all('gauges')
    # A late gauge can settle the round at its own observation minute even after more minutes closed.
    gauge_minutes = [row['observed_minute'] for row in gauges]
    latest = max(gauge_minutes) if gauge_minutes else observed[-1]
    surviving = [row for row in paths_at(store, p['audit'], latest) if row['alive']]
    require(bool(surviving), 'AUDIT_NO_CANDIDATE', audit=p['audit'])
    # The supplementary window closes one minute after the last observable minute.
    require(ctx.minute <= audit['opened_minute'] + OBSERVATION_LIMIT + GAUGE_LAG,
            'AUDIT_SETTLE_WINDOW', audit=p['audit'])
    # Mark the round settled first so section snapshots no longer treat it as an open dispute.
    audit['state'] = 'SETTLED'
    audit['settle_fact'] = ctx.fact
    audit['settled_minute'] = ctx.minute
    audit['observed_minutes'] = observed
    store.update('audits', p['audit'], audit)
    adjustments = []
    for key in audit['sections']:
        b_values = {F(row['b'][key]) for row in surviving}
        require(len(b_values) == 1, 'AUDIT_UNRESOLVED', section=key, field='b',
                candidates=sorted(b_values))
        confirmed_b = next(iter(b_values))
        depth_values = {F(row['after_mm'][key]) for row in surviving}
        require(len(depth_values) == 1, 'AUDIT_UNRESOLVED', section=key, field='W',
                candidates=sorted(depth_values))
        confirmed_W = next(iter(depth_values))
        credential = next((row['gauge'] for row in gauges
                           if row['section'] == key and row['observed_minute'] == latest
                           and F(row['W']) == confirmed_W), None)
        s = store.get('sections', key)
        entry = dict(audit=p['audit'], section=key, minute=latest,
                     ledger_b=F(s['b']), found_b=confirmed_b,
                     ledger_W=F(s['W']), found_W=confirmed_W,
                     gauge=credential, source='gauge' if credential else 'projection',
                     groove_version_before=s['groove_version'], water_gen_before=s['water_gen'],
                     fact=ctx.fact)
        store.insert('audit_adjustments', p['audit'], entry, section=key)
        adjustments.append(entry)
        if confirmed_b != F(s['b']):
            s['groove_version'] += 1
            s['groove_fact'] = ctx.fact
        if confirmed_b != F(s['b']) or confirmed_W != F(s['W']):
            s['water_gen'] += 1
            s['water_fact'] = ctx.fact
        s['b'] = confirmed_b
        s['W'] = confirmed_W
        store.update('sections', key, s)
        ctx.affect(key)
    return dict(audit=p['audit'], state='SETTLED', settle_fact=ctx.fact,
                settled_minute=ctx.minute, adjustments=adjustments,
                alive=audit['alive'], eliminated=audit['eliminated'])


def groove_at(store, section, version):
    """Reconstruct the blockage ratio a groove version was carrying."""
    current = store.get('sections', section)
    if version == current['groove_version']:
        return F(current['b'])
    changes = sorted(store.all('grooves', section=section),
                     key=lambda row: (row['minute'], row['groove_version']))
    after = next((F(row['after']) for row in changes
                  if row['groove_version'] == version), None)
    if after is not None:
        return after
    for row in store.all('audit_adjustments', section=section):
        if row['groove_version_before'] == version:
            return F(row['ledger_b'])
        if row['groove_version_before'] + 1 == version:
            return F(row['found_b'])
    # Version 0 is the seeded groove state, recorded in the case seed rather than as an event.
    require(version == 0, 'AUDIT_UNRESOLVED', section=section, groove_version=version)
    seed = loads(store.db.execute('SELECT seed FROM cases WHERE id=?', (store.case,)).fetchone()[0])
    initial = next(row for row in seed['sections'] if row['section'] == section)
    return F(initial['b'])


def depth_at(store, section, minute):
    """Depth of an audited section at a minute, preferring ascertained audit evidence."""
    for audit in store.all('audits'):
        if section not in audit['sections'] or not (audit['opened_minute'] < minute):
            continue
        paths = [row for row in paths_at(store, audit['audit'], minute) if row['alive']]
        if paths:
            return F(paths[0]['after_mm'][section])
        reading = next((row for row in store.all('gauges')
                        if row['section'] == section and row['observed_minute'] == minute), None)
        if reading:
            return F(reading['W'])
    line = next((row for row in store.all('water', section=section) if row['minute'] == minute),
                None)
    return F(line['after_mm']) if line else F(store.get('sections', section)['W'])


def water_continuity(store, section, measurement, minute):
    """Decide whether water evidence since a measurement stays continuous after an audit.

    ``trajectory`` accepts the mutually compatible surviving path; ``coverage`` demands a
    field gauge reading for every audited minute. Returns (continuous, reasons, evidence).
    """
    audits = [row for row in store.all('audits')
              if section in row['sections'] and row['state'] == 'SETTLED']
    if not audits:
        return True, [], {}
    audit = max(audits, key=lambda row: row['settled_minute'])
    adjustment = next((row for row in store.all('audit_adjustments', section=section)
                       if row['audit'] == audit['audit']), None)
    measured_b = groove_at(store, section, measurement['groove_version'])
    found_b = F(adjustment['found_b']) if adjustment else F(store.get('sections', section)['b'])
    evidence = dict(audit=audit['audit'], policy=audit['policy'],
                    measured_groove_version=measurement['groove_version'], measured_b=measured_b,
                    found_b=found_b, measurement_minute=measurement['minute'],
                    opened_minute=audit['opened_minute'])
    if measured_b != found_b:
        return False, ['GROOVE_REVISED'], evidence
    # Every closed minute after the round opened, including ordinary minutes after settlement,
    # belongs to the water-evidence span the old measurement has to survive.
    span = [row['minute'] for row in store.all('water', section=section)
            if audit['opened_minute'] < row['minute'] <= minute]
    covered = {row['observed_minute'] for row in store.all('gauges')
               if row['section'] == section}
    if audit['policy'] == 'coverage':
        # Under the coverage policy a missing gauge is the deciding gap; the disputed ledger
        # depth is never promoted into a field claim, so no other water reason is inferred.
        missing = [closed for closed in span if closed not in covered]
        if missing:
            evidence['missing_minutes'] = missing
            return False, ['GAUGE_COVERAGE_GAP'], evidence
    start_depth = depth_at(store, section, min(span) - 1) if span else None
    if start_depth is not None and start_depth != F(measurement['model']['W']):
        return False, ['WATER_CHANGED'], evidence
    for closed in span:
        before = depth_at(store, section, closed-1)
        after = depth_at(store, section, closed)
        if before == after:
            continue
        minute_row = store.get('minutes', closed)
        if minute_row and minute_row['wet_start']:
            return False, ['WET_START'], evidence
        return False, ['WATER_CHANGED'], evidence
    evidence['span_minutes'] = span
    evidence['gauges'] = [row['gauge'] for row in store.all('gauges')
                          if row['section'] == section]
    return True, [], evidence
