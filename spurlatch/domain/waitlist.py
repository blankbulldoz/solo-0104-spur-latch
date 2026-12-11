"""候补队列：按入队序号调度的区间等待单。

候补单与票据一样是卷里的版本化行（键 ``w:<id>``），因此随同一 WAL 帧、
不可变段与清单持久化，重开和压实后顺序与授票关系不变。

推进规则在每次提交内、同帧完成：

* 按 ``seq`` 从小到大扫描所有仍在 ``waiting`` 的候补；
* 候补的完整区间与当前活动票（含本帧刚释放/到期后的时钟事实）以及本轮
  已经签出的票都不相交时，立即为其签发要求的完整区间票；
* 与已签出票相交的候补保留等待——相交链由此严格按入队先后得票；
* 扫描覆盖整条队列，彼此相离的候补不会被队首的阻塞链搁置；
* 候补期限在排队期间被卷时钟越过的，标记为 ``expired``。
"""
from dataclasses import dataclass, replace
from uuid import uuid4

from spurlatch.domain.grant import Grant
from spurlatch.domain.input import clock, label
from spurlatch.domain.interval import Interval
from spurlatch.errors import RequestError

WAIT_PREFIX = 'w:'
WAITING = 'waiting'
GRANTED = 'granted'
EXPIRED = 'expired'
CANCELED = 'canceled'
STATES = {WAITING, GRANTED, EXPIRED, CANCELED}
MAX_SEQ = 2**53 - 1

_MISSING = object()


def wait_key(wait_id):
    return f'{WAIT_PREFIX}{wait_id}'


@dataclass(frozen=True)
class Wait:
    id: str
    seq: int
    arena: str
    owner: str
    start: int
    end: int
    until: int
    state: str
    ticket: str | None

    @property
    def span(self):
        return Interval(self.start, self.end)

    @classmethod
    def issue(cls, seq, arena, owner, span, until):
        return cls(uuid4().hex, seq, arena, owner, span.start, span.end,
                   until, WAITING, None)

    @classmethod
    def decode(cls, row):
        if not isinstance(row, dict) or set(row) != {
                'id', 'seq', 'arena', 'owner', 'start', 'end', 'until', 'state', 'ticket'}:
            raise RequestError(422, 'invalid_wait')
        wait_id = row['id']
        if not isinstance(wait_id, str) or len(wait_id) != 32 or \
                any(ch not in '0123456789abcdef' for ch in wait_id):
            raise RequestError(422, 'invalid_wait_id')
        seq = row['seq']
        if type(seq) is not int or not 1 <= seq <= MAX_SEQ:
            raise RequestError(422, 'invalid_wait_seq')
        state = row['state']
        if state not in STATES:
            raise RequestError(422, 'invalid_wait_state')
        ticket = row['ticket']
        if ticket is not None:
            if not isinstance(ticket, str) or len(ticket) != 32 or \
                    any(ch not in '0123456789abcdef' for ch in ticket):
                raise RequestError(422, 'invalid_ticket')
        if state == GRANTED and ticket is None:
            raise RequestError(422, 'invalid_wait')
        if state != GRANTED and ticket is not None:
            raise RequestError(422, 'invalid_wait')
        span = Interval.parse(row['start'], row['end'])
        return cls(wait_id, seq, label(row['arena']), label(row['owner']),
                   span.start, span.end, clock(row['until']), state, ticket)

    def encode(self):
        return {
            'id': self.id, 'seq': self.seq, 'arena': self.arena, 'owner': self.owner,
            'start': self.start, 'end': self.end, 'until': self.until,
            'state': self.state, 'ticket': self.ticket,
        }

    def with_state(self, state, ticket=None):
        return replace(self, state=state, ticket=ticket)


def enqueue(view, arena, owner, span, until):
    """登记一张候补单；序号取卷内既有候补的最大序号 +1。"""
    if until <= view.now:
        raise RequestError(409, 'elapsed_deadline')
    seq = max((wait.seq for wait in view.waits()), default=0) + 1
    wait = Wait.issue(seq, arena, owner, span, until)
    return {wait_key(wait.id): wait.encode()}, {'wait': wait.encode(), 'grant': None}


def cancel(view, wait_id):
    wait = view.wait(wait_id)
    if wait is None:
        raise RequestError(404, 'unknown_wait')
    if wait.state != WAITING:
        raise RequestError(409, 'wait_not_waiting', state=wait.state)
    updated = wait.with_state(CANCELED).encode()
    return {wait_key(wait.id): updated}, {'canceled': updated}


def _latest_values(state, revision, changes, prefix):
    """合并已落盘的最新版本与本提交暂存行，返回 key -> value（None 为墓碑）。"""
    values = {}
    for row in state.scan(revision, prefix=prefix):
        values[row.key] = row.value
    for key, value in changes.items():
        if key.startswith(prefix):
            values[key] = value
    return values


def plan_promotions(state, revision, changes):
    """计算本提交内应同帧完成的候补推进行。

    返回 ``(extra_changes, promoted)``；``extra_changes`` 中与入队行同名的
    ``w:`` 键会覆盖其初始 waiting 值，使“入队即可得票”的候补只留下 granted 版本。
    """
    clock_value = changes.get('!clock', _MISSING)
    if clock_value is _MISSING:
        clock_row = state.get('!clock', revision)
        now = clock_row.value if clock_row is not None else 0
    else:
        now = clock_value if clock_value is not None else 0

    grant_values = _latest_values(state, revision, changes, 't:')
    occupied = []
    for value in grant_values.values():
        if value is None:
            continue
        grant = Grant.decode(value)
        if grant.active(now):
            occupied.append(grant)

    wait_values = _latest_values(state, revision, changes, WAIT_PREFIX)
    waits = [Wait.decode(value) for value in wait_values.values() if value is not None]
    waits.sort(key=lambda wait: wait.seq)

    extra = {}
    promoted = []
    tentative = list(occupied)
    for wait in waits:
        if wait.state != WAITING:
            continue
        if wait.until <= now:
            extra[wait_key(wait.id)] = wait.with_state(EXPIRED).encode()
            continue
        span = wait.span
        if any(grant.arena == wait.arena and grant.span.overlaps(span)
               for grant in tentative):
            continue
        grant = Grant.issue(wait.arena, wait.owner, span, wait.until)
        extra[f't:{grant.ticket}'] = grant.encode()
        updated = wait.with_state(GRANTED, grant.ticket).encode()
        extra[wait_key(wait.id)] = updated
        tentative.append(grant)
        promoted.append({'wait': updated, 'grant': grant.encode()})
    return extra, promoted
