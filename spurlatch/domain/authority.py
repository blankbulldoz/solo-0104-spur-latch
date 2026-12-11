from spurlatch.domain.grant import Grant
from spurlatch.errors import RequestError

CLOCK_KEY = '!clock'

# Prefix stop details (machine readable, carried in stop_reason.detail).
DETAIL_TICKET_UNAVAILABLE = 'ticket_unavailable'
DETAIL_ARENA_MISMATCH = 'arena_mismatch'
DETAIL_START_BEFORE = 'start_before_ticket'
DETAIL_START_AT_END = 'start_at_ticket_end'
DETAIL_TICKET_END = 'ticket_end'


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
        """Whole-span verification. The response shape is the original contract:
        exactly allowed/reason/revision/clock, decided on one snapshot."""
        grant, reason = self.lookup(ticket)
        if grant and (grant.arena != arena or not grant.span.covers(span)):
            reason = 'outside_ticket'
        return {'allowed': reason is None, 'reason': reason, 'revision': self.revision, 'clock': self.now}

    def occupant_at(self, arena, position, exclude_ticket=None):
        """Active grant in ``arena`` whose half-open span contains ``position``,
        read from this Authority's snapshot."""
        for grant in self.grants(arena):
            if grant.ticket == exclude_ticket:
                continue
            if grant.start <= position < grant.end:
                return grant
        return None

    def prefix_permit(self, ticket, arena, span):
        """Maximum writable prefix of ``span`` beginning at ``span.start``.

        The ticket row, the volume clock and every neighboring occupancy fact
        are all read through this single Authority at ``self.revision``, so the
        returned ``revision``/``clock`` reproduce the decision via
        :meth:`recheck`; a revoked ticket is never paired with a newer boundary
        because the live read always targets the current revision.
        """
        revision, now = self.revision, self.now
        start, end = span.start, span.end

        grant, reason = self.lookup(ticket)
        arena_mismatch = grant is not None and grant.arena != arena
        if reason is None and arena_mismatch:
            reason = 'outside_ticket'

        prefix_start = start
        prefix_end = start
        stop_code = reason
        detail = None
        stop_at = start
        ticket_start = None
        ticket_end = None

        if reason is not None or grant is None:
            # No live ticket authorizes the request start: the writable prefix is
            # empty. Name the occupant currently sitting at the start when one
            # exists, purely as the stop reason for the driver.
            if stop_code == 'outside_ticket':
                detail = DETAIL_ARENA_MISMATCH
            else:
                detail = DETAIL_TICKET_UNAVAILABLE
            blocker_grant = self.occupant_at(arena, start)
            blocker = blocker_grant.encode() if blocker_grant else None
        else:
            ticket_start, ticket_end = grant.start, grant.end
            if grant.start <= start < grant.end:
                prefix_start = start
                prefix_end = min(end, grant.end)
            else:
                # The first requested byte is already outside the ticket, so the
                # prefix anchored at the request start has length zero even if a
                # later part of the request would lie inside the ticket.
                prefix_start = prefix_end = start

            if prefix_end >= end:
                return self._prefix_payload(
                    allowed=True, reason=None, revision=revision, clock=now,
                    ticket=ticket, arena=arena, span=span,
                    prefix_start=prefix_start, prefix_end=prefix_end,
                    complete=True, stop=None)

            stop_code = 'outside_ticket'
            if start < grant.start:
                detail = DETAIL_START_BEFORE
                stop_at = start
            elif start >= grant.end:
                detail = DETAIL_START_AT_END
                stop_at = start
            else:
                detail = DETAIL_TICKET_END
                stop_at = prefix_end
            blocker_grant = self.occupant_at(arena, stop_at, exclude_ticket=ticket)
            blocker = blocker_grant.encode() if blocker_grant else None

        stop = {
            'code': stop_code,
            'detail': detail,
            'at': stop_at,
            'ticket_start': ticket_start,
            'ticket_end': ticket_end,
            'blocker': blocker,
        }
        return self._prefix_payload(
            allowed=False, reason=stop_code, revision=revision, clock=now,
            ticket=ticket, arena=arena, span=span,
            prefix_start=prefix_start, prefix_end=prefix_end,
            complete=False, stop=stop)

    def recheck(self, ticket, arena, span, clock=None, prefix=False):
        """Recompute a permit decision from this snapshot. Used by the audit
        endpoint with the revision/clock carried by an earlier response."""
        if prefix:
            decision = self.prefix_permit(ticket, arena, span)
        else:
            decision = self.permit(ticket, arena, span)
        if clock is not None and clock != self.now:
            raise RequestError(409, 'clock_mismatch', returned_clock=self.now)
        return decision

    def permit_prefix(self, ticket, arena, span):
        """Alias for :meth:`prefix_permit` for callers using the verb-first name."""
        return self.prefix_permit(ticket, arena, span)

    @staticmethod
    def _prefix_payload(*, allowed, reason, revision, clock, ticket, arena, span,
                        prefix_start, prefix_end, complete, stop):
        length = prefix_end - prefix_start
        blocker = stop['blocker'] if stop else None
        return {
            # Original verification fields, with the same whole-span meaning.
            'allowed': allowed,
            'reason': reason,
            'revision': revision,
            'clock': clock,
            # Prefix extension (canonical contract).
            'mode': 'prefix',
            'ticket': ticket,
            'arena': arena,
            'request': {'start': span.start, 'end': span.end},
            'prefix': {'start': prefix_start, 'end': prefix_end, 'length': length},
            'advance_to': prefix_end,
            'writable_bytes': length,
            'prefix_allowed': length > 0,
            'complete': complete,
            'stop_reason': stop,
            # Flat aliases for driver-side field access.
            'prefix_start': prefix_start,
            'prefix_end': prefix_end,
            'prefix_length': length,
            'writable_start': prefix_start,
            'writable_end': prefix_end,
            'can_advance_to': prefix_end,
            'writable': length,
            'stop_code': stop['code'] if stop else None,
            'stopped_at': stop['at'] if stop else None,
            'blocked_by': blocker,
        }
