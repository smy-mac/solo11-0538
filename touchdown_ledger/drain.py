"""Frozen precipitation intervals, groove provenance and minute water balance."""
from fractions import Fraction as F

from .inputs import require


def rain(ctx, p):
    require(p['start'] >= ctx.minute and 1 <= p['end'] - p['start'] <= 1440, 'RAIN_INTERVAL')
    store = ctx.store
    require(store.get('rain', p['rain']) is None, 'RAIN_ID_EXISTS')
    require(not any(row['start'] < p['end'] and p['start'] < row['end']
                    for row in store.all('rain')), 'RAIN_OVERLAP')
    entry = dict(p, fact=ctx.fact)
    store.insert('rain', p['rain'], entry)
    return entry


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
    lines = []
    for s in store.sections():
        key = s['section']
        before = F(s['W'])
        incoming = intensity / 60
        capacity = F(s['s']) * F(s['g']) * (1-F(s['b']))
        out = min(before+incoming, capacity)
        spill = max(F(0), before+incoming-out-5)
        after = before+incoming-out-spill
        if not (0 <= after <= 5 and before+incoming == out+spill+after):
            raise ArithmeticError('Invalid minute water balance')
        if after != before or wet_start:
            s.update(water_gen=s['water_gen']+1, water_fact=ctx.fact)
        s['W'] = after
        store.update('sections', key, s)
        line = dict(section=key, minute=ctx.minute, rain=rain['rain'], fact=ctx.fact,
                    groove_version=s['groove_version'], groove_fact=s['groove_fact'], b=s['b'],
                    before_mm=before, in_mm=incoming, capacity_mm=capacity, out_mm=out,
                    spill_mm=spill, after_mm=after, water_gen=s['water_gen'])
        store.insert('water', ctx.minute, line, section=key)
        lines.append(line)
        ctx.affect(key)
        if len(lines) == 1 and ctx.fault:
            ctx.fault('after_first_water')
    store.db.execute('UPDATE cases SET last_rain=? WHERE id=?', (str(intensity), store.case))
    return dict(entry, postings=lines)


def change_groove(ctx, p, clearing):
    store = ctx.store
    key = p['section']
    s = store.get('sections', key, 'UNKNOWN_SECTION')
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
