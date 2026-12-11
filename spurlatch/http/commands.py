import re

from spurlatch.domain import changes
from spurlatch.domain.input import MAX_TICK, clock, label, token
from spurlatch.domain.interval import Interval
from spurlatch.errors import RequestError

# Batch renewal accepts the canonical names plus a few plain aliases so callers
# built against the task wording ("a batch of succession tickets and a minimum
# remaining duration") can address the same atomic operation.
TICKET_KEYS = (
    'tickets', 'ticket', 'ticket_ids', 'ticket-ids', 'ids',
    'ticket_list', 'tickets_list', 'succession_tickets', 'batch_tickets',
)
# Markers that distinguish a batch-shaped body on the historical /renew entry
# from the strict single-ticket {"ticket": str, "until": int} contract.
BATCH_LIST_MARKERS = tuple(key for key in TICKET_KEYS if key != 'ticket')
MIN_REMAINING_KEYS = (
    'min_remaining', 'minimum_remaining', 'min_remaining_ticks',
    'min_remaining_duration', 'minimum_remaining_duration',
    'min_ttl', 'minimum_ttl', 'min_duration', 'min_remain', 'remaining_min',
)
BATCH_LIMIT = 1024
_SPLIT = re.compile(r'[\s,;，、]+')


def fields(data, *names):
    if set(data) != set(names):
        raise RequestError(422, 'invalid_fields', fields=list(names))
    return [data[name] for name in names]


def _ticket_list(data):
    raw = None
    for key in TICKET_KEYS:
        if key in data:
            raw = data[key]
            break
    if isinstance(raw, str):
        values = [part for part in _SPLIT.split(raw.strip()) if part]
    elif isinstance(raw, list):
        values = raw
    else:
        raise RequestError(422, 'invalid_tickets')
    if not values or len(values) > BATCH_LIMIT:
        raise RequestError(422, 'invalid_tickets', limit=BATCH_LIMIT)
    ordered = []
    seen = set()
    for item in values:
        ticket = token(item)
        if ticket not in seen:
            seen.add(ticket)
            ordered.append(ticket)
    return ordered


def _min_remaining(data):
    for key in MIN_REMAINING_KEYS:
        if key in data:
            value = data[key]
            if type(value) is not int or not 0 <= value <= MAX_TICK:
                raise RequestError(422, 'invalid_min_remaining')
            return value
    raise RequestError(422, 'invalid_fields', fields=['min_remaining'])


def is_batch_request(data):
    return (isinstance(data.get('ticket'), list)
            or any(key in data for key in BATCH_LIST_MARKERS)
            or any(key in data for key in MIN_REMAINING_KEYS))


def obtain(volume, data):
    arena, owner, start, end, until = fields(data, 'arena', 'owner', 'start', 'end', 'until')
    return volume.change(changes.obtain, label(arena), label(owner), Interval.parse(start, end), clock(until))


def transfer(volume, data):
    ticket, owner, start, end = fields(data, 'ticket', 'owner', 'start', 'end')
    return volume.change(changes.transfer, token(ticket), label(owner), Interval.parse(start, end))


def renew(volume, data):
    # The single-ticket contract stays strict and unchanged.  A batch-shaped
    # body on the historical /renew entry is forwarded to the same atomic
    # batch operation as /renew-batch.
    if is_batch_request(data):
        return renew_batch(volume, data)
    ticket, until = fields(data, 'ticket', 'until')
    return volume.change(changes.renew, token(ticket), clock(until))


def renew_batch(volume, data):
    tickets = _ticket_list(data)
    min_remaining = _min_remaining(data)
    return volume.change(changes.renew_batch, tickets, min_remaining)


def release(volume, data):
    ticket, = fields(data, 'ticket')
    return volume.change(changes.release, token(ticket))


def advance(volume, data):
    now, = fields(data, 'clock')
    return volume.change(changes.advance, clock(now))


def permit(volume, data):
    ticket, arena, start, end = fields(data, 'ticket', 'arena', 'start', 'end')
    return volume.permit(token(ticket), label(arena), Interval.parse(start, end))
