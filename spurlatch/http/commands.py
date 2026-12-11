from spurlatch.domain import changes
from spurlatch.domain.input import clock, label, token
from spurlatch.domain.interval import Interval
from spurlatch.errors import RequestError


def fields(data, *names):
    if set(data) != set(names):
        raise RequestError(422, 'invalid_fields', fields=list(names))
    return [data[name] for name in names]


def obtain(volume, data):
    if 'segments' in data or 'spans' in data or 'ranges' in data:
        return obtain_batch(volume, data)
    arena, owner, start, end, until = fields(data, 'arena', 'owner', 'start', 'end', 'until')
    return volume.change(changes.obtain, label(arena), label(owner), Interval.parse(start, end), clock(until))


def segments(value):
    if not isinstance(value, list) or not 0 < len(value) <= 256:
        raise RequestError(422, 'invalid_segments')
    parsed = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {'arena', 'start', 'end'}:
            raise RequestError(422, 'invalid_segment')
        parsed.append((label(item['arena']), Interval.parse(item['start'], item['end'])))
    return parsed


def obtain_batch(volume, data):
    key = next(name for name in ('segments', 'spans', 'ranges') if name in data)
    owner, until, spans = fields(data, 'owner', 'until', key)
    return volume.change(changes.obtain_batch, label(owner), segments(spans), clock(until))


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
