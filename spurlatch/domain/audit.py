"""Durable occupancy audit.

Every state change made while auditing is enabled appends immutable event rows
under ``a:<revision>:<order>``. A baseline row ``!audit:base`` records the commit
and clock at which auditing was enabled; grants already active there get a
baseline event. A window row ``!audit:<id>`` records the query, the enabling
edge and the commit/clock upper bound.

Replaying a window scans only the event rows visible at its recorded bound, so
the same order, time boundaries and held ranges come back after a reopen, even
after flush or compaction. Grants that only take effect after the window was
issued cannot appear in it.
"""
import re

from spurlatch.domain.grant import Grant
from spurlatch.domain.input import clock, label
from spurlatch.domain.interval import Interval
from spurlatch.errors import DamagedVolume, RequestError

BASE_KEY = '!audit:base'
WINDOW_PREFIX = '!audit:'
EVENT_PREFIX = 'a:'
EVENT_KEY = re.compile(r'a:(\d{20}):(\d{6})')
WINDOW_ID = re.compile(r'[0-9a-f]{32}')

EVENT_FIELDS = ('clock', 'kind', 'ticket', 'arena', 'owner', 'start', 'end',
                'until', 'previous_until', 'effective')
QUERY_FIELDS = {'arena', 'start', 'end', 'clock_from', 'clock_to', 'limit'}
WINDOW_FIELDS = {'from_revision', 'from_clock', 'to_revision', 'to_clock', 'query'}
BASE_FIELDS = {'revision', 'clock'}
GRANT_FIELDS = {'ticket', 'arena', 'owner', 'start', 'end', 'until'}

ISSUE_KINDS = frozenset({'baseline', 'obtain', 'transfer_in', 'residual'})
CLOSE_KINDS = frozenset({'release', 'transfer_out'})
KINDS = ISSUE_KINDS | CLOSE_KINDS | {'renew', 'expiry'}
ISSUE_RANK = {'baseline': 0, 'transfer_out': 1, 'release': 1, 'renew': 2, 'expiry': 3,
              'transfer_in': 4, 'residual': 4, 'obtain': 4}

DEFAULT_LIMIT = 256
MAX_LIMIT = 1024
CEILING = 2**62


def window_key(handle):
    return f'{WINDOW_PREFIX}{handle}'


def event_key(revision, order):
    return f'{EVENT_PREFIX}{revision:020d}:{order:06d}'


def event_value(now, kind, grant, previous_until=None, effective=None):
    return {'clock': now, 'kind': kind, 'ticket': grant['ticket'], 'arena': grant['arena'],
            'owner': grant['owner'], 'start': grant['start'], 'end': grant['end'],
            'until': grant['until'], 'previous_until': previous_until, 'effective': effective}


def valid_event(value):
    """Validate one event payload and return its grant."""
    if not isinstance(value, dict) or set(value) != set(EVENT_FIELDS):
        raise RequestError(422, 'invalid_audit_event')
    if value['kind'] not in KINDS:
        raise RequestError(422, 'invalid_audit_event')
    now = clock(value['clock'])
    grant = Grant.decode({name: value[name] for name in GRANT_FIELDS})
    previous, effective = value['previous_until'], value['effective']
    if previous is not None:
        clock(previous)
    if effective is not None:
        clock(effective)
    if value['kind'] == 'renew':
        if previous is None or grant.until <= previous or now >= previous:
            raise RequestError(422, 'invalid_audit_event')
    elif value['kind'] == 'expiry':
        if effective != grant.until or now < grant.until:
            raise RequestError(422, 'invalid_audit_event')
    elif previous is not None or effective is not None:
        raise RequestError(422, 'invalid_audit_event')
    return grant


class EventLog:
    """Collects the audit rows of one commit in lifecycle order.

    Until auditing is enabled the log is inert, so the enabling commit stays a
    clean baseline.
    """

    def __init__(self, enabled=False):
        self.enabled = enabled
        self.entries = []

    def note(self, now, kind, grant, previous_until=None, effective=None):
        if not self.enabled:
            return
        value = event_value(now, kind, grant, previous_until, effective)
        valid_event(value)
        self.entries.append((kind, value))

    def join(self, revision, changes):
        self.entries.sort(key=lambda entry: ISSUE_RANK[entry[0]])
        for order, (_, value) in enumerate(self.entries):
            changes[event_key(revision, order)] = value
        return changes


def check_event(key, value):
    match = EVENT_KEY.fullmatch(key) if isinstance(key, str) else None
    if match is None:
        raise DamagedVolume('无效复盘事件键')
    try:
        valid_event(value)
    except RequestError as exc:
        raise DamagedVolume('无效复盘事件数据') from exc
    return int(match[1]), int(match[2])


def check_base(value):
    if not isinstance(value, dict) or set(value) != BASE_FIELDS:
        raise DamagedVolume('无效复盘起点')
    revision = value['revision']
    if type(revision) is not int or revision < 1:
        raise DamagedVolume('无效复盘起点序号')
    try:
        clock(value['clock'])
    except RequestError as exc:
        raise DamagedVolume('无效复盘起点时钟') from exc
    return value


def _bounds(value):
    start, end = value.get('clock_from'), value.get('clock_to')
    if start is not None:
        start = clock(start)
    if end is not None:
        end = clock(end)
    if start is not None and end is not None and start > end:
        raise RequestError(422, 'invalid_clock_range')
    return start, end


def check_query(value):
    if not isinstance(value, dict) or set(value) != QUERY_FIELDS:
        raise DamagedVolume('无效复盘查询')
    try:
        label(value['arena'])
        span = Interval.parse(value['start'], value['end'])
        start, end = _bounds(value)
        limit = value['limit']
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise DamagedVolume('无效复盘查询上限')
    except RequestError as exc:
        raise DamagedVolume('无效复盘查询') from exc
    return {'arena': value['arena'], 'start': span.start, 'end': span.end,
            'clock_from': start, 'clock_to': end, 'limit': limit}


def check_window(key, value):
    handle = key[len(WINDOW_PREFIX):] if isinstance(key, str) else ''
    if not WINDOW_ID.fullmatch(handle) or not isinstance(value, dict) or set(value) != WINDOW_FIELDS:
        raise DamagedVolume('无效复盘窗口')
    try:
        first, last = value['from_revision'], value['to_revision']
        if type(first) is not int or first < 1:
            raise DamagedVolume('无效复盘窗口起点')
        if type(last) is not int or last < first:
            raise DamagedVolume('无效复盘窗口上界')
        if clock(value['from_clock']) > clock(value['to_clock']):
            raise DamagedVolume('无效复盘窗口时钟范围')
        check_query(value['query'])
    except RequestError as exc:
        raise DamagedVolume('无效复盘窗口') from exc
    return handle


def parse_query(data):
    if set(data) - QUERY_FIELDS or not {'arena', 'start', 'end'} <= set(data):
        raise RequestError(422, 'invalid_fields',
                           fields=['arena', 'start', 'end', 'clock_from', 'clock_to', 'limit'])
    span = Interval.parse(data['start'], data['end'])
    limit = data.get('limit')
    if limit is None:
        limit = DEFAULT_LIMIT
    elif type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise RequestError(422, 'invalid_limit')
    start, end = _bounds(data)
    return {'arena': label(data['arena']), 'start': span.start, 'end': span.end,
            'clock_from': start, 'clock_to': end, 'limit': limit}


def bound_query(query, first, last):
    """Fill in and validate clock bounds against the enabling edge and now."""
    low = query['clock_from'] if query['clock_from'] is not None else first
    high = query['clock_to'] if query['clock_to'] is not None else last
    low, high = clock(low), clock(high)
    if low < first or high > last or low > high:
        raise RequestError(422, 'outside_window', from_clock=first, to_clock=last)
    return {**query, 'clock_from': low, 'clock_to': high}


def event_row(row):
    """Decode one stored event row into an ordered event."""
    revision, order = check_event(row.key, row.value)
    if revision != row.revision:
        raise DamagedVolume('复盘事件序号与行不一致')
    return {'revision': revision, 'order': order, **row.value}


def _revision_at(events, value, fallback):
    """Last commit at or before a clock value, or fallback."""
    found = [event['revision'] for event in events if event['clock'] <= value]
    return max(found, default=fallback)


class _Record:
    __slots__ = ('ticket', 'owner', 'start', 'end', 'until', 'begin', 'finish',
                 'from_kind', 'to_kind', 'open', 'order')

    def __init__(self, event):
        self.ticket, self.owner = event['ticket'], event['owner']
        self.start, self.end, self.until = event['start'], event['end'], event['until']
        # A commit is atomic, so a boundary is clock plus commit. Two changes
        # at one clock value in different commits stay distinct, which keeps a
        # brief tenure visible.
        self.begin = (event['clock'], event['revision'])
        self.order = event['order']
        self.from_kind = event['kind']
        self.finish = None
        self.to_kind = None
        self.open = False


def _records(events, floor, ceiling, arena, span):
    found = {}
    for event in events:
        if event['arena'] != arena or not Interval(event['start'], event['end']).overlaps(span):
            continue
        kind = event['kind']
        if kind in ISSUE_KINDS:
            found[event['ticket']] = _Record(event)
            continue
        record = found.get(event['ticket'])
        if record is None or record.finish is not None:
            continue
        if kind == 'renew':
            record.until = event['until']
        elif kind == 'expiry':
            record.finish = (event['effective'], event['revision'])
            record.to_kind = 'expiry'
        else:
            record.finish = (event['clock'], event['revision'])
            record.to_kind = kind
    output = []
    for record in found.values():
        begin = max(record.begin, floor)
        if record.begin < floor:
            record.from_kind = 'bound'
        if record.finish is None:
            finish, record.open, record.to_kind = ceiling, True, 'bound'
        else:
            finish = min(record.finish, ceiling)
            record.open = record.finish > ceiling
            if record.open:
                record.to_kind = 'bound'
        if begin > finish or (begin == finish and not record.open):
            continue
        record.begin, record.finish = begin, finish
        output.append(record)
    return output


def _stamp(point):
    """Render a boundary; the ceiling sentinel marks an open end."""
    value, revision = point
    if revision == CEILING:
        revision = None
    return {'clock': value, 'revision': revision}


def _holder(record):
    return {'ticket': record.ticket, 'owner': record.owner, 'start': record.start,
            'end': record.end, 'until': record.until, 'from_kind': record.from_kind,
            'to_kind': record.to_kind, 'open': record.open}


def _periods(records, floor, ceiling):
    points = {floor, ceiling}
    for record in records:
        points.add(record.begin)
        points.add(record.finish)
    ordered = sorted(points)
    periods = []
    for low, high in zip(ordered, ordered[1:]):
        holders = [record for record in records if record.begin <= low and high <= record.finish]
        holders.sort(key=lambda record: (record.begin, record.order, record.ticket))
        if holders:
            periods.append({'from': _stamp(low), 'to': _stamp(high), 'gap': False,
                            'holders': [_holder(record) for record in holders]})
        elif periods and periods[-1]['gap']:
            periods[-1]['to'] = _stamp(high)
        else:
            periods.append({'from': _stamp(low), 'to': _stamp(high), 'gap': True,
                            'holders': []})
    # A tenure opened in the window's final commit has no clock span left, but
    # it still holds at the upper edge; report it as an open instant.
    instant = sorted((record for record in records
                      if record.open and record.begin == record.finish == ceiling),
                     key=lambda record: (record.order, record.ticket))
    if instant:
        periods.append({'from': _stamp(ceiling), 'to': _stamp(ceiling), 'gap': False,
                        'holders': [_holder(record) for record in instant]})
    return periods


def timeline(events, window, query):
    """Ordered occupancy of the query span inside the window's bounds.

    Clock bounds map to revision bounds so changes issued at one clock value
    keep their commit order; the recorded edge revisions are used when a bound
    coincides with the window edge, which keeps replay stable.
    """
    arena, span = query['arena'], Interval(query['start'], query['end'])
    first, last = window['from_revision'], window['to_revision']
    clock_from, clock_to = query['clock_from'], query['clock_to']
    # Interior bounds resolve clock to commit order: the floor sits just before
    # the first commit at that clock, the ceiling just after the last one. At a
    # window edge the recorded revision is authoritative, which keeps replay
    # exact even when no event happens to fall on the edge clock.
    floor = (clock_from,
             first if clock_from == window['from_clock']
             else _revision_at(events, clock_from - 1, first - 1))
    ceiling = (clock_to,
               last if clock_to == window['to_clock']
               else _revision_at(events, clock_to, last))
    records = _records(events, floor, ceiling, arena, span)
    points = {span.start, span.end}
    for record in records:
        low, high = max(record.start, span.start), min(record.end, span.end)
        if low < high:
            points.add(low)
            points.add(high)
    ordered = sorted(points)
    segments = []
    truncated = False
    for start, end in zip(ordered, ordered[1:]):
        if len(segments) >= query['limit']:
            truncated = True
            break
        local = [record for record in records if record.start <= start and record.end >= end]
        segments.append({'start': start, 'end': end, 'gap': not local,
                         'timeline': _periods(local, floor, ceiling)})
    following = segments[-1]['end'] if truncated and segments else None
    return {'segments': segments, 'truncated': truncated, 'next_start': following,
            'from': _stamp(floor), 'to': _stamp(ceiling)}
