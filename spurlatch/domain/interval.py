from dataclasses import dataclass

from spurlatch.errors import RequestError

LIMIT = 2**31


@dataclass(frozen=True, order=True)
class Interval:
    start: int
    end: int

    @classmethod
    def parse(cls, start, end):
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= LIMIT:
            raise RequestError(422, 'invalid_interval')
        return cls(start, end)

    def overlaps(self, other):
        return self.start < other.end and other.start < self.end

    def covers(self, other):
        return self.start <= other.start and other.end <= self.end

    def subtract(self, other):
        """Yield the parts of this interval outside one covered sub-span."""
        if self.start < other.start:
            yield Interval(self.start, other.start)
        if other.end < self.end:
            yield Interval(other.end, self.end)

    def remainder(self, spans):
        """Yield the parts of this interval not covered by non-overlapping spans."""
        cursor = self.start
        for span in sorted(spans):
            if cursor < span.start:
                yield Interval(cursor, span.start)
            cursor = max(cursor, span.end)
        if cursor < self.end:
            yield Interval(cursor, self.end)


def disjoint(spans):
    """True when the spans never touch, so their union splits a ticket cleanly."""
    ordered = sorted(spans)
    return all(earlier.end <= later.start for earlier, later in zip(ordered, ordered[1:]))
