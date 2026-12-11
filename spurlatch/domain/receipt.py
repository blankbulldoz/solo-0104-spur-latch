from dataclasses import asdict, dataclass

from spurlatch.domain.input import clock, label, token
from spurlatch.domain.interval import Interval
from spurlatch.errors import RequestError

RECEIPT_FIELDS = {'job', 'ticket', 'arena', 'owner', 'start', 'end', 'until', 'clock', 'revision'}
CLAIM_FIELDS = {'job', 'ticket', 'arena', 'start', 'end'}


@dataclass(frozen=True)
class Claim:
    """One writer report: a job identity and the range it says it covered."""

    job: str
    ticket: str
    arena: str
    span: Interval

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict) or set(row) != CLAIM_FIELDS:
            raise RequestError(422, 'invalid_claim')
        return cls(label(row['job']), token(row['ticket']), label(row['arena']),
                   Interval.parse(row['start'], row['end']))

    def encode(self):
        return {'job': self.job, 'ticket': self.ticket, 'arena': self.arena,
                'start': self.span.start, 'end': self.span.end}


@dataclass(frozen=True)
class Receipt:
    """Durable proof that a claimed range was reported under a ticket valid at the time."""

    job: str
    ticket: str
    arena: str
    owner: str
    start: int
    end: int
    until: int
    clock: int
    revision: int

    @property
    def span(self):
        return Interval(self.start, self.end)

    @classmethod
    def record(cls, claim, grant, now, revision):
        if type(revision) is not int or revision < 1:
            raise RequestError(422, 'invalid_receipt')
        return cls(claim.job, grant.ticket, grant.arena, grant.owner, claim.span.start,
                   claim.span.end, grant.until, now, revision)

    @classmethod
    def decode(cls, row, revision):
        if not isinstance(row, dict) or set(row) != RECEIPT_FIELDS:
            raise RequestError(422, 'invalid_receipt')
        job = label(row['job'])
        ticket = token(row['ticket'])
        arena = label(row['arena'])
        owner = label(row['owner'])
        span = Interval.parse(row['start'], row['end'])
        until = clock(row['until'])
        now = clock(row['clock'])
        recorded = row['revision']
        if type(recorded) is not int or recorded != revision or recorded < 1:
            raise RequestError(422, 'invalid_receipt')
        return cls(job, ticket, arena, owner, span.start, span.end, until, now, recorded)

    def encode(self):
        return asdict(self)

    def answers(self, claim):
        return (self.job == claim.job and self.ticket == claim.ticket
                and self.arena == claim.arena
                and self.start == claim.span.start and self.end == claim.span.end)
