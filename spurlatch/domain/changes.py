from dataclasses import replace

from spurlatch.domain.authority import CLOCK_KEY, grant_key, receipt_key
from spurlatch.domain.grant import Grant
from spurlatch.domain.receipt import Claim, Receipt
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


def release(view, ticket):
    grant = view.require(ticket)
    return {grant_key(ticket): None}, {'released': grant.encode()}


def advance(view, now):
    if now <= view.now:
        raise RequestError(409, 'clock_not_advanced')
    expired = sorted(grant.ticket for grant in view.grants() if grant.until <= now)
    return {CLOCK_KEY: now}, {'clock': now, 'expired': expired}


def report_batch(view, claims):
    """Classify every writer report under one current view and stage new receipts."""
    staged = {}
    changes = {}
    results = []
    for index, claim in enumerate(claims):
        existing = staged.get(claim.job) or view.receipt(claim.job)
        if existing is not None:
            if existing.answers(claim):
                results.append({'index': index, 'job': claim.job, 'outcome': 'replayed',
                                'receipt': existing.encode()})
            else:
                results.append({'index': index, 'job': claim.job, 'outcome': 'rejected',
                                'error': 'receipt_conflict', 'receipt': existing.encode()})
            continue
        grant, reason = view.lookup(claim.ticket)
        if reason:
            results.append({'index': index, 'job': claim.job, 'outcome': 'rejected', 'error': reason})
            continue
        if grant.arena != claim.arena or not grant.span.covers(claim.span):
            results.append({'index': index, 'job': claim.job, 'outcome': 'rejected', 'error': 'outside_ticket'})
            continue
        receipt = Receipt.record(claim, grant, view.now, view.revision + 1)
        staged[claim.job] = receipt
        changes[receipt_key(claim.job)] = receipt.encode()
        results.append({'index': index, 'job': claim.job, 'outcome': 'confirmed',
                        'receipt': receipt.encode()})
    confirmed = sum(row['outcome'] == 'confirmed' for row in results)
    replayed = sum(row['outcome'] == 'replayed' for row in results)
    return changes, {'results': results, 'confirmed': confirmed, 'replayed': replayed,
                     'rejected': len(results) - confirmed - replayed}


def report(view, claim):
    changes, result = report_batch(view, [claim])
    row = result['results'][0]
    if row['outcome'] == 'rejected':
        details = {'receipt': row['receipt']} if 'receipt' in row else {}
        raise RequestError(409, row['error'], **details)
    return changes, {'receipt': row['receipt'], 'replayed': row['outcome'] == 'replayed'}
