from spurlatch.domain import changes, waitlist
from spurlatch.domain.input import clock, label, token, wait_token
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


def permit(volume, data):
    ticket, arena, start, end = fields(data, 'ticket', 'arena', 'start', 'end')
    return volume.permit(token(ticket), label(arena), Interval.parse(start, end))


def wait_enqueue(volume, data):
    arena, owner, start, end, until = fields(data, 'arena', 'owner', 'start', 'end', 'until')
    reply = volume.change(waitlist.enqueue, label(arena), label(owner),
                          Interval.parse(start, end), clock(until))
    queued = reply['wait']
    own_promotion = next((item for item in reply.get('promoted', [])
                           if item['wait']['id'] == queued['id']), None)
    # 以提交后的现行版本为准：入队即满足时同一帧已把候补改写为 granted。
    current = volume.wait_get(queued['id'])['wait']
    reply['wait'] = current
    reply['grant'] = own_promotion['grant'] if own_promotion is not None else None
    if current['state'] == waitlist.WAITING:
        queue = volume.waitlist(arena=current['arena'])['waits']
        reply['position'] = sum(item['state'] == waitlist.WAITING and item['seq'] <= current['seq']
                               for item in queue)
    else:
        reply['position'] = 0
    return reply


def wait_cancel(volume, data):
    wait_id, = fields(data, 'id')
    return volume.change(waitlist.cancel, wait_token(wait_id))
