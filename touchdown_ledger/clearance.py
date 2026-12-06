"""Reservation intake and current-minute clearance issuance.

The booking desk keeps a *joint* feasible schedule for every still-active
reservation instead of locking the earliest candidate minute.  A booking
receipt therefore only promises that some allowed minute can be arranged; the
actual minute is locked when the duty officer issues the clearance at the
current clock minute.  Issuance re-checks the two-minute separation against
every already signed clearance, proves a long enough continuous ``OPEN``
interval with measurement credentials, and verifies that the reservations
left behind still have a joint schedule.

All state lives in the case-scoped SQLite tables ``reservations`` and
``clearances`` and is written through the same event service as the other
domains, so accepted booking/issue events replay through ``audit``.
"""
from . import assure
from .inputs import Rejected, require

#: Consecutive actually signed clearance slips must be at least this many
#: integer minutes apart.  The boundary (exactly two) is allowed.
SPACING_MINUTES = 2

BOOKED = 'BOOKED'
EXPIRED = 'EXPIRED'
ISSUED = 'ISSUED'

#: Booking receipts never carry a locked minute: the approach seat must wait
#: for a window issuance.  Issue receipts are the actual clearance slips.
DISPATCH_WINDOW = 'WINDOW_PENDING'
DISPATCH_CLEARED = 'CLEARED'


def reservation_id(row):
    return row.get('reservation') or row.get('id')


def feasible_assignment(reservations, fixed_minutes, *, now=0,
                        spacing=SPACING_MINUTES):
    """Find a conflict-free minute assignment for the given reservations.

    ``reservations`` are data rows (or dicts) with ``reservation``/``id`` and
    an integer ``minutes`` list.  ``fixed_minutes`` are the pinned minutes of
    already signed clearances.  Every chosen minute must be ``spacing`` away
    from every fixed minute and from every other chosen minute, and no chosen
    minute may be before ``now``.

    Returns ``{reservation_id: minute}`` for the first deterministic solution
    (MRV variable order, ascending candidate minutes), or ``None`` when the
    whole set cannot be scheduled.
    """
    variables = []
    for row in reservations:
        rid = reservation_id(row)
        candidates = sorted(m for m in row['minutes'] if m >= now)
        variables.append((rid, candidates))
    fixed = sorted({int(m) for m in fixed_minutes})
    assignment = {}
    chosen = []

    def compatible(minute):
        return all(abs(minute - fixed_minute) >= spacing for fixed_minute in fixed) and \
            all(abs(minute - used) >= spacing for used in chosen)

    def search():
        if len(assignment) == len(variables):
            return dict(assignment)
        # Minimum-remaining-values: schedule the most constrained reservation
        # first; ties follow the stored (id) order.
        best = None
        best_values = None
        for rid, candidates in variables:
            if rid in assignment:
                continue
            values = [minute for minute in candidates if compatible(minute)]
            if not values:
                return None
            if (best is None or len(values) < len(best_values)
                    or (len(values) == len(best_values) and rid < best)):
                best, best_values = rid, values
        for minute in best_values:
            assignment[best] = minute
            chosen.append(minute)
            solution = search()
            if solution is not None:
                return solution
            chosen.pop()
            del assignment[best]
        return None

    return search()


def open_runs(store, minute):
    """Maximal geometric runs of contiguous, currently ``OPEN`` sections.

    Sections tile the runway from metre 0 and are sorted by start.  A run is
    ``{'start', 'end', 'sections': [section rows...]}`` with integer metres.
    A non-OPEN section breaks a run even though the geometry is continuous.
    """
    runs = []
    current = None
    for section in store.sections():
        status = assure.status(store, section, minute)
        if status['state'] == 'OPEN':
            if current is not None and current['end'] == section['start']:
                current['end'] = section['end']
                current['sections'].append(section)
            else:
                current = {'start': section['start'], 'end': section['end'],
                           'sections': [section]}
                runs.append(current)
        else:
            current = None
    return runs


def interval_credentials(run, start, end, store):
    """Build per-section measurement evidence for ``[start, end)``."""
    credentials = []
    for section in run['sections']:
        overlap_start = max(start, section['start'])
        overlap_end = min(end, section['end'])
        if overlap_start >= overlap_end:
            continue
        measurement = store.get('measurements', section['measurement'])
        require(measurement is not None, 'NO_MEASUREMENT', section=section['section'])
        credentials.append(dict(
            section=section['section'],
            section_start=section['start'], section_end=section['end'],
            interval_start=overlap_start, interval_end=overlap_end,
            length=overlap_end - overlap_start,
            state='OPEN',
            measurement=measurement['id'],
            measured_minute=measurement['minute'],
            device=measurement['device'],
            calibration=measurement['calibration'],
            calibration_generation=measurement['calibration_gen'],
            surface_generation=section['surface_gen'],
            measurement_surface_generation=measurement['surface_gen'],
            water_generation=section['water_gen'],
            measurement_water_generation=measurement['water_gen'],
            X=measurement['X'], P=measurement['P'],
            disagreement=measurement['disagreement'], passed=measurement['passed'],
        ))
    return credentials


def locate_interval(store, length, minute):
    """Earliest run and exact-``length`` interval inside it.

    The interval is the half-open metre range ``[start, start + length)``
    beginning at the earliest open run that is long enough.  Returns
    ``(interval, credentials, runs)``; ``interval`` is ``None`` when no run
    can host the required length.
    """
    runs = open_runs(store, minute)
    for run in runs:
        if run['end'] - run['start'] >= length:
            start = run['start']
            end = start + length
            interval = dict(start=start, end=end, length=length)
            credentials = interval_credentials(run, start, end, store)
            return interval, credentials, runs
    return None, [], runs


def active_reservations(store):
    return [row for row in store.all('reservations') if row['state'] == BOOKED]


def joint_plan(store, minute):
    """Current joint schedule over all BOOKED reservations vs signed slips."""
    fixed = [clearance['minute'] for clearance in store.all('clearances')]
    return feasible_assignment(active_reservations(store), fixed, now=minute)


def book(ctx, payload):
    """Accept one reservation after proving the whole active set still fits."""
    store = ctx.store
    rid = payload['reservation']
    require(store.get('reservations', rid) is None, 'RESERVATION_EXISTS',
            reservation=rid)
    minutes = list(payload['minutes'])
    now = ctx.minute
    require(any(minute >= now for minute in minutes), 'CLEARANCE_MINUTES',
            reservation=rid, minute=now, minutes=minutes,
            reason='every allowed minute is before the current minute')
    reservation = dict(
        reservation=rid, length=payload['length'], minutes=minutes,
        state=BOOKED, booked_by=ctx.fact, booked_minute=now,
        clearance=None, issued_minute=None, interval=None,
        expired_by=None, expired_minute=None)
    active = active_reservations(store) + [reservation]
    fixed = [clearance['minute'] for clearance in store.all('clearances')]
    plan = feasible_assignment(active, fixed, now=now)
    require(plan is not None, 'CLEARANCE_SCHEDULE_CONFLICT', reservation=rid,
            length=payload['length'], minutes=minutes,
            fixed_minutes=sorted(fixed),
            active=[row['reservation'] for row in active])
    store.insert('reservations', rid, reservation, state=BOOKED)
    return dict(
        kind='RESERVATION', reservation=rid, state=BOOKED,
        length=payload['length'], minutes=minutes, booked_minute=now,
        spacing_minutes=SPACING_MINUTES,
        # The receipt is not a clearance: no minute is locked here.
        dispatch=DISPATCH_WINDOW, locked_minute=None, plan=plan)


def issue(ctx, payload):
    """Issue the clearance for a reservation at the current clock minute."""
    store = ctx.store
    rid = payload['reservation']
    reservation = store.get('reservations', rid, 'CLEARANCE_UNKNOWN_RESERVATION')
    require(reservation is not None, 'CLEARANCE_UNKNOWN_RESERVATION', reservation=rid)
    now = ctx.minute
    if reservation['state'] == ISSUED:
        raise Rejected('RESERVATION_ISSUED', reservation=rid,
                       clearance=reservation.get('clearance'))
    if reservation['state'] == EXPIRED or max(reservation['minutes']) < now:
        raise Rejected('RESERVATION_EXPIRED', reservation=rid, minute=now,
                       minutes=reservation['minutes'])
    require(now in reservation['minutes'], 'CLEARANCE_MINUTE_NOT_ALLOWED',
            reservation=rid, minute=now, minutes=reservation['minutes'])

    clearances = store.all('clearances')
    fixed = sorted(clearance['minute'] for clearance in clearances)
    too_close = [minute for minute in fixed if abs(now - minute) < SPACING_MINUTES]
    require(not too_close, 'CLEARANCE_SPACING_CONFLICT', minute=now,
            fixed_minutes=fixed, too_close=too_close,
            spacing_minutes=SPACING_MINUTES)

    length = reservation['length']
    interval, credentials, runs = locate_interval(store, length, now)
    require(interval is not None, 'CLEARANCE_NO_INTERVAL', reservation=rid,
            length=length, minute=now,
            open_runs=[dict(start=run['start'], end=run['end'],
                            sections=[section['section'] for section in run['sections']])
                       for run in runs],
            available=[s['section'] for s in store.sections()
                       if assure.status(store, s, now)['state'] == 'OPEN'])

    # The new slip becomes a pinned constraint; the reservations that remain
    # must still admit a joint schedule.  Check before any mutation so a
    # refused issue never consumes the reservation.
    remaining = [row for row in active_reservations(store)
                 if row['reservation'] != rid]
    remaining_plan = feasible_assignment(remaining, fixed + [now], now=now)
    require(remaining_plan is not None, 'CLEARANCE_REMAINING_INFEASIBLE',
            reservation=rid, minute=now, fixed_minutes=sorted(fixed + [now]),
            remaining=[row['reservation'] for row in remaining])

    slip = dict(
        kind='CLEARANCE', id=ctx.fact, reservation=rid, minute=now,
        length=length, spacing_minutes=SPACING_MINUTES,
        interval=interval, credentials=credentials,
        remaining_plan=remaining_plan,
        issued_by=ctx.fact, issued_at=dict(minute=ctx.minute, seq=ctx.seq,
                                          version=ctx.version))
    store.insert('clearances', ctx.fact, slip, reservation=rid, minute=now)
    reservation['state'] = ISSUED
    reservation['clearance'] = ctx.fact
    reservation['issued_minute'] = now
    reservation['interval'] = interval
    store.update('reservations', rid, reservation, state=ISSUED)
    for credential in credentials:
        ctx.affect(credential['section'])
    return slip


def expire_due(ctx):
    """Expire BOOKED reservations whose last allowed minute is before the new
    clock minute (invoked by the ``drain.minute`` close that advances time).

    Returns ``{'expired': [reservation ids...]}``.  Expired reservations are
    excluded from every later joint schedule.
    """
    store = ctx.store
    expired = []
    for reservation in active_reservations(store):
        if max(reservation['minutes']) < ctx.minute:
            reservation['state'] = EXPIRED
            reservation['expired_by'] = ctx.fact
            reservation['expired_minute'] = ctx.minute
            store.update('reservations', reservation['reservation'], reservation,
                         state=EXPIRED)
            expired.append(reservation['reservation'])
    return dict(expired=expired)


def overview(store, minute):
    """Current clearance-domain view for ``clearance show``."""
    reservations = store.all('reservations')
    clearances = store.all('clearances')
    plan = feasible_assignment([row for row in reservations if row['state'] == BOOKED],
                               [row['minute'] for row in clearances], now=minute)
    return dict(minute=minute, spacing_minutes=SPACING_MINUTES,
                dispatch=DISPATCH_WINDOW, feasible=plan is not None, plan=plan,
                reservations=reservations, clearances=clearances)


# Convenience aliases for white-box callers that prefer domain verbs.
reserve = book
grant = issue
find_interval = locate_interval
schedule = feasible_assignment
