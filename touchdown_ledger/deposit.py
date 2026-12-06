"""Frozen touchdown distributions, mass postings and duplicate-shift reviews.

A duplicate-shift review (重报核对单) holds two whole accepted landings while it
is unclear which one was reported twice.  The official glue account is kept
intact while the review is open: ordinary landings, the water account and glue
removal keep posting as usual.  Each candidate's still-present overposting is
recomputed live from the original posting and every removal that was truly
accepted after that landing entered the books, so work performed while the
review hangs reduces the amount that a later settlement must write off.
Settlement appends adjustment postings only; landings, work orders, strip
receipts and historical snapshots are never rewritten.
"""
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


def event_order(store, fact):
    """Accepted coordinate (minute, seq) of a business fact, None when unknown."""
    row = store.db.execute('SELECT minute, seq FROM events WHERE case_id=? AND id=?',
                           (store.case, fact)).fetchone()
    return None if row is None else (row['minute'], row['seq'])


def removal_postings(store, section, after):
    """Strip receipts for a section whose real work was accepted after a point.

    A strip in the same minute as the landing only counts when its accepted
    coordinate is later, so work first and posting afterwards stays separated
    in execution order.
    """
    rows = []
    for strip in store.all('strips'):
        if strip['section'] != section:
            continue
        order = event_order(store, strip['id'])
        if order is not None and after is not None and order > after:
            rows.append((order, strip))
    return [strip for _, strip in sorted(rows, key=lambda item: item[0])]


def candidate_view(store, shift):
    """Per-section surviving glue attributable to one candidate landing.

    posted_g is the original overposting, removed_g what real strip work has
    since taken out of that glue (each accepted strip removes fraction f of
    whatever of the posting still remained), residual_g what settlement would
    have to write off if this shift is the duplicate.
    """
    landing = store.get('landings', shift, 'UNKNOWN_SHIFT')
    after = event_order(store, landing['fact'])
    lines = []
    for posting in store.all('deposits'):
        if posting['shift'] != shift:
            continue
        posted = F(posting['delta_g'])
        residual = posted
        removed = F(0)
        strips = removal_postings(store, posting['section'], after)
        for strip in strips:
            take = residual * F(strip['f'])
            residual -= take
            removed += take
        lines.append(dict(section=posting['section'], posted_g=posted, removed_g=removed,
                          residual_g=residual,
                          strip_facts=[strip['id'] for strip in strips]))
    return dict(shift=shift, fact=landing['fact'], order=after, lines=lines,
                residual_g=sum((line['residual_g'] for line in lines), F(0)))


def open_review(store):
    pending = [row for row in store.all('reviews') if row['state'] == 'OPEN']
    return pending[0] if pending else None


def disputed_sections(store, candidates):
    """Sections where at least one candidate still carries surviving glue."""
    names = set()
    for shift in candidates:
        for line in candidate_view(store, shift)['lines']:
            if line['residual_g'] > 0:
                names.add(line['section'])
    return names


def review(ctx, p):
    store = ctx.store
    require(p['first'] != p['second'], 'REVIEW_SAME_SHIFT')
    for shift in (p['first'], p['second']):
        require(store.get('landings', shift) is not None, 'UNKNOWN_SHIFT', shift=shift)
    require(open_review(store) is None, 'REVIEW_OPEN_EXISTS')
    settled = {row['duplicate'] for row in store.all('reviews') if row['state'] == 'RESOLVED'}
    require(not (set((p['first'], p['second'])) & settled), 'DUPLICATE_SETTLED',
            settled=sorted(settled))
    views = [candidate_view(store, shift) for shift in (p['first'], p['second'])]
    entry = dict(id=p['review'], state='OPEN', opened_by=ctx.fact, opened_minute=ctx.minute,
                 candidates=[p['first'], p['second']], opened_views=views,
                 resolved_by=None, duplicate=None, evidence=None, resolutions=[])
    store.insert('reviews', p['review'], entry)
    return entry


def confirm(ctx, p):
    store = ctx.store
    entry = store.get('reviews', p['review'], 'UNKNOWN_REVIEW')
    require(entry is not None and entry['state'] == 'OPEN', 'REVIEW_NOT_OPEN', review=p['review'])
    require(p['duplicate'] in entry['candidates'], 'REVIEW_CANDIDATE',
            candidates=entry['candidates'])
    views = {shift: candidate_view(store, shift) for shift in entry['candidates']}
    duplicate = views[p['duplicate']]
    adjustments = []
    for line in duplicate['lines']:
        key = line['section']
        s = store.get('sections', key, 'UNKNOWN_SECTION')
        writeoff = line['residual_g']
        record = dict(review=p['review'], section=key, shift=p['duplicate'], fact=ctx.fact,
                      minute=ctx.minute, posted_g=line['posted_g'],
                      removed_g=line['removed_g'], adjustment_g=-writeoff,
                      before_g=F(s['M']), strip_facts=line['strip_facts'])
        if writeoff > 0:
            # The write-off is a bookkeeping correction, not new surface work:
            # the physical surface generation is advanced once so old evidence
            # is re-checked, but damage and water accounts are untouched.
            s.update(M=F(s['M'])-writeoff, surface_gen=s['surface_gen']+1,
                     surface_fact=ctx.fact)
            store.update('sections', key, s)
            ctx.affect(key)
        record['after_g'] = F(s['M'])
        store.insert('adjustments', p['review'], record, section=key)
        adjustments.append(record)
    resolution = dict(confirmed_by=ctx.fact, minute=ctx.minute, evidence=p['evidence'],
                       duplicate=p['duplicate'], views=list(views.values()),
                       adjustments=adjustments)
    entry.update(state='RESOLVED', resolved_by=ctx.fact, resolved_minute=ctx.minute,
                 duplicate=p['duplicate'], evidence=p['evidence'],
                 resolutions=[*entry['resolutions'], resolution])
    store.update('reviews', p['review'], entry)
    return dict(review=p['review'], state='RESOLVED', duplicate=p['duplicate'],
                evidence=p['evidence'], candidates=entry['candidates'],
                candidate_views=list(views.values()), adjustments=adjustments)
