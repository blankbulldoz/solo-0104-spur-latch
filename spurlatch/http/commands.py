from spurlatch.domain import changes
from spurlatch.domain.input import clock, label, token
from spurlatch.domain.interval import Interval
from spurlatch.domain.receipt import Claim
from spurlatch.errors import RequestError


def fields(data, *names):
    if set(data) != set(names):
        raise RequestError(422, 'invalid_fields', fields=list(names))
    return [data[name] for name in names]


def obtain(volume, data):
    arena, owner, start, end, until = fields(data, 'arena', 'owner', 'start', 'end', 'until')
    return volume.change(changes.obtain, label(arena), label(owner), Interval.parse(start, end), clock(until))


def transfer(volume, data):
    ticket, owner, start, end = fields(data, 'ticket', 'owner', 'start', 'end')
    return volume.change(changes.transfer, token(ticket), label(owner), Interval.parse(start, end))


def renew(volume, data):
    ticket, until = fields(data, 'ticket', 'until')
    return volume.change(changes.renew, token(ticket), clock(until))


def release(volume, data):
    ticket, = fields(data, 'ticket')
    return volume.change(changes.release, token(ticket))


def advance(volume, data):
    now, = fields(data, 'clock')
    return volume.change(changes.advance, clock(now))


def permit(volume, data):
    ticket, arena, start, end = fields(data, 'ticket', 'arena', 'start', 'end')
    return volume.permit(token(ticket), label(arena), Interval.parse(start, end))


def report(volume, data):
    job, ticket, arena, start, end = fields(data, 'job', 'ticket', 'arena', 'start', 'end')
    claim = Claim(label(job), token(ticket), label(arena), Interval.parse(start, end))
    return volume.change(changes.report, claim)


def report_batch(volume, data):
    items, = fields(data, 'items')
    if not isinstance(items, list) or not 0 < len(items) <= 64:
        raise RequestError(422, 'invalid_reports')
    claims = [Claim.parse(item) for item in items]
    return volume.change(changes.report_batch, claims)

