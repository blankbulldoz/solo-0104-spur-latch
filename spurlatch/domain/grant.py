from dataclasses import asdict, dataclass
from uuid import uuid4

from spurlatch.domain.input import clock, label, token
from spurlatch.domain.interval import Interval
from spurlatch.errors import RequestError


@dataclass(frozen=True)
class Grant:
    ticket: str
    arena: str
    owner: str
    start: int
    end: int
    until: int

    @property
    def span(self):
        return Interval(self.start, self.end)

    @classmethod
    def issue(cls, arena, owner, span, until):
        return cls(uuid4().hex, arena, owner, span.start, span.end, until)

    @classmethod
    def decode(cls, row):
        if not isinstance(row, dict) or set(row) != {'ticket', 'arena', 'owner', 'start', 'end', 'until'}:
            raise RequestError(422, 'invalid_grant')
        ticket = token(row['ticket'])
        arena = label(row['arena'])
        owner = label(row['owner'])
        span = Interval.parse(row['start'], row['end'])
        return cls(ticket, arena, owner, span.start, span.end, clock(row['until']))

    def encode(self):
        return asdict(self)

    def active(self, now):
        return now < self.until
