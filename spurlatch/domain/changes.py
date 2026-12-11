from dataclasses import replace

from spurlatch.domain.authority import CLOCK_KEY, grant_key
from spurlatch.domain.grant import Grant
from spurlatch.domain.interval import disjoint
from spurlatch.errors import RequestError

PIECE_LIMIT = 64


def obtain(view, arena, owner, span, until):
    if until <= view.now:
        raise RequestError(409, 'elapsed_deadline')
    conflicts = view.conflicts(arena, span)
    if conflicts:
        raise RequestError(409, 'occupied', conflicts=conflicts)
    grant = Grant.issue(arena, owner, span, until)
    return {grant_key(grant.ticket): grant.encode()}, {'grant': grant.encode()}


def _split(original, pieces):
    """Issue one ticket per handoff piece and one per leftover fragment."""
    recipients = [Grant.issue(original.arena, owner, span, original.until) for owner, span in pieces]
    residuals = [Grant.issue(original.arena, original.owner, part, original.until)
                 for part in original.span.remainder(span for _, span in pieces)]
    changes = {grant_key(original.ticket): None}
    for grant in [*recipients, *residuals]:
        changes[grant_key(grant.ticket)] = grant.encode()
    return changes, recipients, residuals


def transfer(view, ticket, owner, span):
    original = view.require(ticket)
    if not original.span.covers(span) or original.owner == owner:
        raise RequestError(409, 'invalid_transfer')
    changes, recipients, residuals = _split(original, [(owner, span)])
    return changes, {'recipient': recipients[0].encode(),
                     'residuals': [grant.encode() for grant in residuals]}


def transfer_many(view, ticket, pieces):
    """Hand one ticket's span to several owners in a single committed change."""
    original = view.require(ticket)
    spans = [span for _, span in pieces]
    if (len(pieces) > PIECE_LIMIT or not spans
            or any(original.owner == owner or not original.span.covers(span) for owner, span in pieces)
            or not disjoint(spans)):
        raise RequestError(409, 'invalid_transfer')
    changes, recipients, residuals = _split(original, pieces)
    return changes, {'recipients': [grant.encode() for grant in recipients],
                     'residuals': [grant.encode() for grant in residuals]}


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
