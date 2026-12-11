from spurlatch.domain import changes
from spurlatch.domain.input import (PREFIX_FLAG_FIELDS, clock, label, permit_mode,
                                    revision as revision_value, token)
from spurlatch.domain.interval import Interval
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


PERMIT_CORE = ('ticket', 'arena', 'start', 'end')
PERMIT_OPTIONAL = frozenset({'mode', *PREFIX_FLAG_FIELDS})


def permit_inputs(data, extra=()):
    allowed = set(PERMIT_CORE) | PERMIT_OPTIONAL | set(extra)
    missing = [name for name in PERMIT_CORE if name not in data]
    unknown = sorted(set(data) - allowed)
    if missing or unknown:
        raise RequestError(422, 'invalid_fields', fields=sorted(allowed))
    ticket = token(data['ticket'])
    arena = label(data['arena'])
    span = Interval.parse(data['start'], data['end'])
    return ticket, arena, span


def permit(volume, data):
    ticket, arena, span = permit_inputs(data)
    if permit_mode(data):
        return volume.prefix_permit(ticket, arena, span)
    # No prefix selector: the historical whole-segment verdict and shape.
    return volume.permit(ticket, arena, span)


def recheck_permit(volume, data):
    ticket, arena, span = permit_inputs(data, extra=('revision', 'clock'))
    revision = revision_value(data['revision']) if 'revision' in data else None
    if revision is None:
        raise RequestError(422, 'invalid_fields', fields=sorted(set(PERMIT_CORE) | PERMIT_OPTIONAL | {'revision', 'clock'}))
    at_clock = clock(data['clock']) if 'clock' in data else None
    return volume.recheck_permit(ticket, arena, span, revision, at_clock, permit_mode(data))
