from spurlatch.domain.grant import Grant
from spurlatch.domain.waitlist import WAIT_PREFIX, Wait, wait_key
from spurlatch.errors import RequestError

CLOCK_KEY = '!clock'


def grant_key(ticket):
    return f't:{ticket}'


class Authority:
    def __init__(self, state, revision):
        self.state = state
        self.revision = revision
        row = state.get(CLOCK_KEY, revision)
        self.now = row.value if row else 0

    def grants(self, arena=None):
        found = []
        for row in self.state.scan(self.revision, prefix='t:'):
            if row.value is not None:
                grant = Grant(**row.value)
                if grant.active(self.now) and (arena is None or grant.arena == arena):
                    found.append(grant)
        return sorted(found, key=lambda item: (item.arena, item.start, item.end, item.ticket))

    def waits(self, arena=None):
        found = []
        for row in self.state.scan(self.revision, prefix=WAIT_PREFIX):
            if row.value is not None:
                wait = Wait.decode(row.value)
                if arena is None or wait.arena == arena:
                    found.append(wait)
        return sorted(found, key=lambda item: item.seq)

    def wait(self, wait_id):
        row = self.state.get(wait_key(wait_id), self.revision)
        if row is None or row.value is None:
            return None
        return Wait.decode(row.value)

    def lookup(self, ticket):
        row = self.state.get(grant_key(ticket), self.revision)
        if row is None or row.value is None:
            return None, 'unknown_ticket'
        grant = Grant(**row.value)
        if not grant.active(self.now):
            return None, 'expired_ticket'
        return grant, None

    def require(self, ticket):
        grant, reason = self.lookup(ticket)
        if reason:
            raise RequestError(409, reason)
        return grant

    def conflicts(self, arena, span):
        return [grant.encode() for grant in self.grants(arena) if grant.span.overlaps(span)]

    def permit(self, ticket, arena, span):
        grant, reason = self.lookup(ticket)
        if grant and (grant.arena != arena or not grant.span.covers(span)):
            reason = 'outside_ticket'
        return {'allowed': reason is None, 'reason': reason, 'revision': self.revision, 'clock': self.now}
