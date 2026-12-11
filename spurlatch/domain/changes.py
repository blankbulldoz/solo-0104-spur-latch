import hashlib
from dataclasses import replace

from spurlatch.domain.authority import CLOCK_KEY, grant_key
from spurlatch.domain.grant import Grant
from spurlatch.errors import RequestError


def obtain(view, arena, owner, span, until):
    if until <= view.now:
        raise RequestError(409, 'elapsed_deadline')
    conflicts = view.conflicts(arena, span)
    if conflicts:
        raise RequestError(409, 'occupied', conflicts=conflicts)
    grant = Grant.issue(arena, owner, span, until)
    return {grant_key(grant.ticket): grant.encode()}, {'grant': grant.encode()}


def batch_identity(grants):
    joined = '\n'.join(sorted(grant.ticket for grant in grants))
    return hashlib.sha256(joined.encode('ascii')).hexdigest()[:32]


def batch_conflicts(view, segments):
    wanted = {}
    for index, (arena, span) in enumerate(segments):
        wanted.setdefault(arena, []).append((index, span))
    found = {}
    hit = set()
    for grant in view.grants():
        for index, span in wanted.get(grant.arena, ()):
            if grant.span.overlaps(span):
                found[grant.ticket] = grant.encode()
                hit.add(index)
    return [found[ticket] for ticket in sorted(found)], sorted(hit)


def obtain_batch(view, owner, segments, until):
    if until <= view.now:
        raise RequestError(409, 'elapsed_deadline')
    pairs = [[left, right] for left in range(len(segments)) for right in range(left + 1, len(segments))
             if segments[left][0] == segments[right][0] and segments[left][1].overlaps(segments[right][1])]
    if pairs:
        raise RequestError(409, 'occupied', conflicts=[{'segment': pair} for pair in pairs], segments=pairs)
    conflicts, hit = batch_conflicts(view, segments)
    if conflicts:
        raise RequestError(409, 'occupied', conflicts=conflicts, segments=hit)
    grants = [Grant.issue(arena, owner, span, until) for arena, span in segments]
    changes = {grant_key(grant.ticket): grant.encode() for grant in grants}
    receipt = {'group': batch_identity(grants), 'confirmed': True, 'count': len(grants),
               'grants': [grant.encode() for grant in grants]}
    return changes, receipt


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


def release(view, ticket):
    grant = view.require(ticket)
    return {grant_key(ticket): None}, {'released': grant.encode()}


def advance(view, now):
    if now <= view.now:
        raise RequestError(409, 'clock_not_advanced')
    expired = sorted(grant.ticket for grant in view.grants() if grant.until <= now)
    return {CLOCK_KEY: now}, {'clock': now, 'expired': expired}
