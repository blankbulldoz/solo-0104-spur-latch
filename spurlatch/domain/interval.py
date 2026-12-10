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
        if self.start < other.start:
            yield Interval(self.start, other.start)
        if other.end < self.end:
            yield Interval(other.end, self.end)
