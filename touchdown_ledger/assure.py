"""Calibration, measurements, local work and immutable handovers."""
from fractions import Fraction as F

from . import deposit
from .deposit import density
from .inputs import require


def clip(value):
    return min(F(1), max(F(0), value))


def model(s):
    glue = density(s) / 200
    water = F(s['W']) / 10
    damage = F(s['D']) / 20
    base = F(4, 5)
    return dict(base=base, G=density(s), glue=glue, water=water, damage=damage,
                M=s['M'], A=s['A'], W=s['W'], D=s['D'], P=clip(base-glue-water-damage))


def interpretation_model(s, effective_mass):
    """Model values for one compatible glue account on the same section.

    Water depth and damage are shared physical facts; only the effective glue
    mass (official account minus the candidate's surviving overposting) moves.
    """
    terms = model(dict(s, M=effective_mass))
    terms['effective_M'] = effective_mass
    return terms


def pass_check(X, P):
    difference = abs(X-P)
    reasons = [code for failed, code in ((P < F(1, 2), 'MODEL_LOW'),
                                         (X < F(1, 2), 'READING_LOW'),
                                         (difference > F(1, 20), 'MODEL_DISAGREEMENT'))
               if failed]
    return dict(P=P, disagreement=difference, passed=not reasons, reasons=reasons)


def review_context(store, section):
    """The open review that still disputes a section, with its candidate views."""
    review = deposit.open_review(store)
    if review is None:
        return None
    if section not in deposit.disputed_sections(store, review['candidates']):
        return None
    views = [deposit.candidate_view(store, shift) for shift in review['candidates']]
    return dict(review=review, views=views)


def calibrate(ctx, p):
    store = ctx.store
    device = store.get('devices', p['device'], 'UNKNOWN_DEVICE')
    require(p['u']-p['z'] >= F(1, 5), 'CALIBRATION_SPAN')
    generation = device['generation']+1
    entry = dict(p, id=ctx.fact, generation=generation, start=ctx.minute, end=ctx.minute+10)
    store.insert('calibrations', ctx.fact, entry, device=p['device'])
    store.update('devices', p['device'], dict(generation=generation, calibration=ctx.fact))
    for s in store.sections():
        if s['measurement']:
            measurement = store.get('measurements', s['measurement'])
            if measurement['device'] == p['device']:
                ctx.affect(s['section'])
    return entry


def section_evidence(s):
    return {key: s[key] for key in ('surface_gen', 'surface_fact', 'water_gen', 'water_fact',
                                    'groove_version', 'groove_fact')}


def measure(ctx, p):
    store = ctx.store
    key = p['section']
    s = store.get('sections', key, 'UNKNOWN_SECTION')
    require(s['work'] is None, 'WORK_ACTIVE', work=s['work'])
    device = store.get('devices', p['device'], 'UNKNOWN_DEVICE')
    require(device['calibration'] is not None, 'NO_CALIBRATION')
    cal = store.get('calibrations', device['calibration'])
    require(cal['start'] <= ctx.minute < cal['end'], 'CALIBRATION_EXPIRED', calibration=cal['id'])
    z, u = F(cal['z']), F(cal['u'])
    points = {name: dict(point, x=clip(F(4, 5)*(point['r']-z)/(u-z)
                                      + (point['v']-40)/1000 + (point['T']-20)/1000))
              for name, point in p['points'].items()}
    X = min(point['x'] for point in points.values())
    terms = model(s)
    P = terms['P']
    difference = abs(X-P)
    reasons = [code for failed, code in ((P < F(1, 2), 'MODEL_LOW'), (X < F(1, 2), 'READING_LOW'),
                                         (difference > F(1, 20), 'MODEL_DISAGREEMENT')) if failed]
    # While a duplicate-shift review disputes this section, the measurement is
    # evidence for every compatible glue interpretation.  The default daily
    # policy signs off an opening only when all interpretations pass, so the
    # qualification survives settlement choosing one of them.
    context = review_context(store, key)
    interpretations = []
    review_passed = None
    review_id = None
    if context is not None:
        review_id = context['review']['id']
        official_mass = F(s['M'])
        for view in context['views']:
            line = next((row for row in view['lines'] if row['section'] == key), None)
            residual = F(0) if line is None else line['residual_g']
            effective = official_mass - residual
            check = pass_check(X, interpretation_model(s, effective)['P'])
            interpretations.append(dict(shift=view['shift'], residual_g=residual,
                                        effective_M=effective, model=interpretation_model(
                                            s, effective), **check))
        review_passed = all(item['passed'] for item in interpretations)
    entry = dict(section=key, id=ctx.fact, minute=ctx.minute, device=p['device'],
                 calibration=cal['id'], calibration_gen=cal['generation'], points=points,
                 X=X, P=P, disagreement=difference, model=terms, passed=not reasons,
                 reasons=reasons, review=review_id, review_passed=review_passed,
                 interpretations=interpretations, **section_evidence(s))
    store.insert('measurements', ctx.fact, entry, section=key, calibration=cal['id'])
    s['measurement'] = ctx.fact
    store.update('sections', key, s)
    ctx.affect(key)
    return entry


def update_surface(ctx, s, **changes):
    s.update(changes, surface_gen=s['surface_gen']+1, surface_fact=ctx.fact)
    ctx.store.update('sections', s['section'], s)
    ctx.affect(s['section'])


def close(ctx, p):
    store = ctx.store
    key, work = p['section'], p['work']
    s = store.get('sections', key, 'UNKNOWN_SECTION')
    require(s['work'] is None, 'WORK_ACTIVE', work=s['work'])
    require(store.get('orders', work) is None, 'WORK_ID_EXISTS')
    entry = dict(section=key, work=work, opened_by=ctx.fact, start=ctx.minute, state='ACTIVE')
    store.insert('orders', work, entry, section=key, state='ACTIVE')
    update_surface(ctx, s, work=work)
    return entry


def active(ctx, work):
    order = ctx.store.get('orders', work, 'UNKNOWN_WORK')
    require(order['state'] == 'ACTIVE', 'WORK_NOT_ACTIVE', work=work)
    return order, ctx.store.get('sections', order['section'])


def strip(ctx, p):
    order, s = active(ctx, p['work'])
    require(p['method'] in ('gentle', 'hard'), 'UNKNOWN_METHOD')
    require(0 < p['a'] <= s['A'], 'COVERAGE_LIMIT', A=s['A'])
    fraction = p['a']/s['A']
    mass, damage = F(s['M']), F(s['D'])
    removed = mass*fraction
    after_damage = damage+(1 if p['method'] == 'gentle' else 3)*fraction
    require(after_damage <= 1, 'DAMAGE_LIMIT', predicted_D=after_damage)
    require(removed > 0, 'NO_REMOVAL')
    update_surface(ctx, s, M=mass-removed, D=after_damage)
    entry = dict(p, id=ctx.fact, section=order['section'], minute=ctx.minute, f=fraction,
                 before_g=mass, removed_g=removed, after_g=s['M'], before_D=damage,
                 after_D=s['D'], surface_gen=s['surface_gen'])
    ctx.store.insert('strips', ctx.fact, entry, work=p['work'])
    return entry


def finish(ctx, p):
    work = p['work']
    order, s = active(ctx, work)
    postings = ctx.store.all('strips', work=work)
    require(bool(postings), 'NO_COMPLETED_STRIP')
    entry = dict(order, state='COMPLETE', end=ctx.minute, finished_by=ctx.fact,
                 strips=[row['id'] for row in postings])
    ctx.store.update('orders', work, entry, state='COMPLETE')
    update_surface(ctx, s, work=None)
    return entry


def review_opening(store, s, measurement, minute):
    """Re-check a measurement signed off while a review was pending.

    The opening continues after settlement only when the review chose one of
    the interpretations already verified, and water evidence, calibration and
    real surface work have not changed since the measurement.
    """
    review = store.get('reviews', measurement['review'])
    if review is None or review['state'] != 'RESOLVED':
        return None
    chosen = next((item for item in measurement.get('interpretations', [])
                   if item['shift'] == review['duplicate']), None)
    if not measurement.get('review_passed') or chosen is None:
        return dict(reasons=['MEASUREMENT_FAILED'], review=review, chosen=chosen, valid=False)
    device = store.get('devices', measurement['device'])
    cal = store.get('calibrations', device['calibration'])
    reasons = []
    # The settlement itself advanced the surface generation; any further real
    # surface work (or a later adjustment) invalidates the signed-off evidence.
    if s['surface_fact'] not in (measurement['surface_fact'], review['resolved_by']):
        reasons.append('SURFACE_CHANGED')
    if s['water_gen'] != measurement['water_gen']:
        reasons.append('WATER_CHANGED')
    if cal['generation'] != measurement['calibration_gen']:
        reasons.append('CALIBRATION_REPLACED')
    if not cal['start'] <= minute < cal['end']:
        reasons.append('CALIBRATION_EXPIRED')
    measured_at = deposit.event_order(store, measurement['id'])
    for strip in store.all('strips'):
        if strip['section'] == s['section']:
            order = deposit.event_order(store, strip['id'])
            if order is not None and measured_at is not None and order > measured_at:
                reasons.append('SURFACE_CHANGED')
                break
    return dict(reasons=reasons, review=review, chosen=chosen, valid=not reasons)


def status(store, s, minute):
    measurement = store.get('measurements', s['measurement']) if s['measurement'] else None
    evidence = dict(section_evidence(s), measurement=s['measurement'], work=s['work'],
                    measurement_surface_gen=None, measurement_water_gen=None,
                    measurement_calibration_gen=None, measurement_calibration=None,
                    measurement_surface_fact=None, measurement_water_fact=None,
                    current_calibration=None, current_calibration_gen=None,
                    review=None, review_state=None)
    reasons = []
    if measurement:
        device = store.get('devices', measurement['device'])
        cal = store.get('calibrations', device['calibration'])
        evidence.update(device=measurement['device'], current_calibration=cal['id'],
                        current_calibration_gen=cal['generation'],
                        measurement_calibration=measurement['calibration'],
                        measurement_calibration_gen=measurement['calibration_gen'],
                        measurement_surface_gen=measurement['surface_gen'],
                        measurement_water_gen=measurement['water_gen'],
                        measurement_surface_fact=measurement['surface_fact'],
                        measurement_water_fact=measurement['water_fact'])
        if s['surface_gen'] != measurement['surface_gen']:
            reasons.append('SURFACE_CHANGED')
        if s['water_gen'] != measurement['water_gen']:
            reasons.append('WATER_CHANGED')
        if cal['generation'] != measurement['calibration_gen']:
            reasons.append('CALIBRATION_REPLACED')
        if not cal['start'] <= minute < cal['end']:
            reasons.append('CALIBRATION_EXPIRED')
    else:
        reasons.append('NO_MEASUREMENT')
    if s['work']:
        state, reasons = 'WORK_CLOSED', ['WORK_ACTIVE']
    elif measurement and measurement.get('review'):
        context = review_context(store, s['section'])
        if context is not None:
            # Pending review: the official account alone never decides a
            # disputed section.  Evidence staleness (water, calibration,
            # surface) gates first; while fresh, every compatible
            # interpretation must pass the model/reading/deviation limits.
            evidence['review'] = context['review']['id']
            evidence['review_state'] = 'OPEN'
            if reasons:
                state = 'NEEDS_TEST'
            elif not measurement.get('review_passed'):
                state = 'BLOCKED'
                failed = []
                for item in measurement['interpretations']:
                    failed.extend(f'{item["shift"]}:{code}' for code in item['reasons'])
                reasons = ['MEASUREMENT_FAILED', *failed]
            else:
                state = 'OPEN'
        else:
            # The review has settled: keep the signed-off opening only while
            # its water, calibration and real-surface basis still holds.
            opening = review_opening(store, s, measurement, minute)
            evidence['review'] = measurement['review']
            evidence['review_state'] = opening['review']['state']
            if opening is None:
                state, reasons = 'NEEDS_TEST', ['NO_MEASUREMENT']
            elif opening['valid']:
                state, reasons = 'OPEN', []
            elif 'MEASUREMENT_FAILED' in opening['reasons']:
                chosen = opening['chosen']
                state = 'BLOCKED'
                reasons = ['MEASUREMENT_FAILED',
                           *[f'{chosen["shift"] if chosen else "?"}:{code}'
                             for code in (chosen['reasons'] if chosen else ['MODEL_DISAGREEMENT'])]]
            else:
                state = 'NEEDS_TEST'
                reasons = opening['reasons']
    elif reasons:
        state = 'NEEDS_TEST'
    elif not measurement['passed']:
        state, reasons = 'BLOCKED', ['MEASUREMENT_FAILED', *measurement['reasons']]
    else:
        state = 'OPEN'
    return dict(state=state, reasons=reasons, evidence=evidence)


def snapshot(store, minute, seq, version):
    sections = [dict(s, model=model(s), **status(store, s, minute)) for s in store.sections()]
    lists = dict(available=[], closed=[], needs_test=[], blocked=[], work_closed=[])
    groups = dict(OPEN='available', WORK_CLOSED='work_closed', NEEDS_TEST='needs_test', BLOCKED='blocked')
    for s in sections:
        key = s['section']
        lists[groups[s['state']]].append(key)
        if s['state'] in ('WORK_CLOSED', 'BLOCKED'):
            lists['closed'].append(key)
    pending = deposit.open_review(store)
    review = None
    if pending is not None:
        review = dict(id=pending['id'], candidates=pending['candidates'],
                      disputed=sorted(deposit.disputed_sections(store, pending['candidates'])),
                      views=[deposit.candidate_view(store, shift)
                             for shift in pending['candidates']])
    return dict(case=store.case, minute=minute, seq=seq, version=version,
                review=review, sections=sections, **lists)


def handover(ctx, p):
    entry = dict(snapshot(ctx.store, ctx.minute, ctx.seq, ctx.version), id=ctx.fact)
    ctx.store.insert('handovers', ctx.fact, entry)
    for s in entry['sections']:
        ctx.affect(s['section'])
    return entry
