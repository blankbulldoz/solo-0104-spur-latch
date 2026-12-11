from spurlatch.domain import changes
from spurlatch.domain.input import clock, label, token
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


def transfers(volume, data):
    ticket, pieces = fields(data, 'ticket', 'pieces')
    return volume.change(changes.transfer_many, token(ticket), parse_pieces(pieces))


def parse_pieces(pieces):
    if not isinstance(pieces, list) or not pieces or len(pieces) > changes.PIECE_LIMIT:
        raise RequestError(422, 'invalid_pieces')
    parts = []
    for piece in pieces:
        if not isinstance(piece, dict) or set(piece) != {'owner', 'start', 'end'}:
            raise RequestError(422, 'invalid_pieces')
        parts.append((label(piece['owner']), Interval.parse(piece['start'], piece['end'])))
    return parts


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
