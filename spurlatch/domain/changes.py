from dataclasses import replace

from spurlatch.domain.authority import CLOCK_KEY, grant_key
from spurlatch.domain.grant import Grant
from spurlatch.domain.input import MAX_TICK
from spurlatch.errors import RequestError


def obtain(view, arena, owner, span, until):
    if until <= view.now:
        raise RequestError(409, 'elapsed_deadline')
    conflicts = view.conflicts(arena, span)
    if conflicts:
        raise RequestError(409, 'occupied', conflicts=conflicts)
    grant = Grant.issue(arena, owner, span, until)
    return {grant_key(grant.ticket): grant.encode()}, {'grant': grant.encode()}


def transfer(view, ticket, owner, span):
    original = view.require(ticket)
    if not original.span.covers(span) or original.owner == owner:
        raise RequestError(409, 'invalid_transfer')
    recipient = Grant.issue(original.arena, owner, span, original.until)
    residuals = [Grant.issue(original.arena, original.owner, part, original.until)
                 for part in original.span.subtract(span)]
    changes = {grant_key(ticket): None}
    for grant in [recipient, *residuals]:
        changes[grant_key(grant.ticket)] = grant.encode()
    return changes, {'recipient': recipient.encode(), 'residuals': [grant.encode() for grant in residuals]}


def renew(view, ticket, until):
    grant = view.require(ticket)
    if until <= grant.until:
        raise RequestError(409, 'deadline_not_extended')
    updated = replace(grant, until=until).encode()
    return {grant_key(ticket): updated}, {'grant': updated}


def renew_batch(view, tickets, min_remaining):
    """Renew a succession batch against the single clock of processing time.

    Every ticket is judged at ``view.now`` (the clock row of the commit base):
    an active ticket whose remaining duration already reaches
    ``min_remaining`` keeps its original deadline; a shorter one is topped up
    to ``now + min_remaining``.  Any ticket that is expired, released or
    otherwise unknown aborts the whole batch before a single row is produced.
    Only topped-up tickets become change rows, so the commit stays one frame
    and the receipt lists a complete result for every requested ticket.
    """
    now = view.now
    if type(min_remaining) is not int or not 0 <= min_remaining <= MAX_TICK:
        raise RequestError(422, 'invalid_min_remaining')
    if now + min_remaining > MAX_TICK:
        raise RequestError(422, 'deadline_out_of_range', clock=now,
                           min_remaining=min_remaining)

    results = []
    changes = {}
    blockers = []
    for ticket in tickets:
        grant, reason = view.lookup(ticket)
        if grant is None:
            blockers.append({'ticket': ticket, 'reason': reason})
            continue
        remaining_before = grant.until - now
        entry = {
            'ticket': grant.ticket,
            'arena': grant.arena,
            'owner': grant.owner,
            'start': grant.start,
            'end': grant.end,
            'clock': now,
            'min_remaining': min_remaining,
            'until_before': grant.until,
            'remaining_before': remaining_before,
        }
        if remaining_before >= min_remaining:
            entry.update(action='kept', changed=False, until=grant.until,
                         remaining=remaining_before, grant=grant.encode())
        else:
            until = now + min_remaining
            updated = replace(grant, until=until).encode()
            changes[grant_key(ticket)] = updated
            entry.update(action='extended', changed=True, until=until,
                         remaining=min_remaining, grant=updated)
        results.append(entry)

    if blockers:
        expired = [item for item in blockers if item['reason'] == 'expired_ticket']
        code = 'batch_expired' if expired else 'batch_unavailable'
        raise RequestError(409, code, clock=now, min_remaining=min_remaining,
                           submitted=len(tickets), blockers=blockers,
                           expired=expired)

    kept = sum(1 for item in results if item['action'] == 'kept')
    payload = {
        'clock': now,
        'min_remaining': min_remaining,
        'submitted': len(results),
        'kept': kept,
        'extended': len(results) - kept,
        'results': results,
        'updated': [item['grant'] for item in results if item['changed']],
        'grants': [item['grant'] for item in results],
    }
    return changes, payload


def release(view, ticket):
    grant = view.require(ticket)
    return {grant_key(ticket): None}, {'released': grant.encode()}


def advance(view, now):
    if now <= view.now:
        raise RequestError(409, 'clock_not_advanced')
    expired = sorted(grant.ticket for grant in view.grants() if grant.until <= now)
    return {CLOCK_KEY: now}, {'clock': now, 'expired': expired}
