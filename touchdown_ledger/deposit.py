"""Frozen touchdown distributions and mass postings."""
from fractions import Fraction as F

from .inputs import require


def density(section):
    return F(section['M']) / section['A']


def landing(ctx, p):
    store = ctx.store
    model = store.get('aircraft', p['aircraft'], 'UNKNOWN_AIRCRAFT')
    existing = store.get('landings', p['shift'])
    require(existing is None, 'SHIFT_CONFLICT' if existing and existing['input'] != p
            else 'SHIFT_EXISTS', shift=p['shift'])
    sections = store.sections()
    require(set(model['p']) == {s['section'] for s in sections}, 'INVALID_DISTRIBUTION')
    total = p['n'] * F(model['q'])
    lines = []
    store.insert('landings', p['shift'], dict(input=p, total_g=total, fact=ctx.fact,
                                           minute=ctx.minute, q=model['q']))
    for s in sections:
        key = s['section']
        probability = F(model['p'][key])
        delta = total * probability
        before = F(s['M'])
        if delta:
            s.update(M=before+delta, surface_gen=s['surface_gen']+1, surface_fact=ctx.fact)
            store.update('sections', key, s)
            ctx.affect(key)
        line = dict(section=key, shift=p['shift'], fact=ctx.fact, probability=probability,
                    before_g=before, delta_g=delta, after_g=s['M'], density_g_m2=density(s),
                    surface_gen=s['surface_gen'])
        store.insert('deposits', p['shift'], line, section=key)
        lines.append(line)
    require(sum(row['delta_g'] for row in lines) == total, 'INVALID_DISTRIBUTION')
    return dict(shift=p['shift'], total_g=total, postings=lines)
