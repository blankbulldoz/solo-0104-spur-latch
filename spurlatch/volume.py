from pathlib import Path
from threading import RLock
from time import perf_counter
from uuid import uuid4

from spurlatch.disk.locking import VolumeLock
from spurlatch.disk.replay import reopen
from spurlatch.disk.transaction import make_rows
from spurlatch.domain import audit
from spurlatch.domain.authority import Authority
from spurlatch.domain.views import Views
from spurlatch.errors import RequestError
from spurlatch.jobs import Jobs
from spurlatch.maintenance import Maintenance

AUDIT_DEADLINE = 1.0


class Volume:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.guard = VolumeLock(self.root)
        try:
            recovered = reopen(self.root)
            self.catalog = recovered.catalog
            self.state = recovered.state
            self.wal = recovered.active
            self.revision = recovered.revision
            self.recovery = recovered.report
            self.base = recovered.base
            self.lock = RLock()
            self.views = Views()
            self.blocked = False
            self.jobs = Jobs(self.lock)
            self.maintenance = Maintenance(self)
        except BaseException:
            self.guard.close()
            raise

    def close(self):
        self.jobs.close()
        self.guard.close()

    def writable(self):
        if self.blocked:
            raise RequestError(503, 'volume_read_only')

    def _commit(self, changes):
        revision = self.revision + 1
        rows = make_rows(revision, changes)
        try:
            self.wal.append(revision, rows)
        except OSError as exc:
            self.blocked = True
            raise RequestError(503, 'commit_uncertain') from exc
        self.state.active.extend(rows)
        self.revision = revision
        return revision, rows

    def change(self, operation, *args):
        with self.lock:
            self.writable()
            authority = Authority(self.state, self.revision, self.base is not None)
            changes, result = operation(authority, *args)
            revision, _ = self._commit(authority.events.join(self.revision + 1, changes))
            return {'revision': revision, **result}

    def _enable_audit(self):
        """Persist the enabling point and the grants already active there.

        Called lazily right before the first audit; the window's lower bound is
        therefore exactly the commit that enabled auditing.
        """
        with self.lock:
            if self.base is not None:
                return self.base
            authority = Authority(self.state, self.revision)
            changes = {audit.BASE_KEY: {'revision': self.revision + 1, 'clock': authority.now}}
            log = audit.EventLog(enabled=True)
            for grant in authority.grants():
                log.note(authority.now, 'baseline', grant.encode())
            log.join(self.revision + 1, changes)
            revision, _ = self._commit(changes)
            self.base = {'revision': revision, 'clock': authority.now}
            return self.base

    def enable_audit(self):
        """Expose the enabling point, creating it on first use."""
        with self.lock:
            self.writable()
            return {'audit': dict(self._enable_audit())}

    def audit(self, data):
        started = perf_counter()
        query = audit.parse_query(data)
        with self.lock:
            self.writable()
            base = self._enable_audit()
            authority = Authority(self.state, self.revision)
            first, last = base['clock'], authority.now
            if query['clock_from'] is not None and query['clock_from'] < first:
                raise RequestError(422, 'outside_window', from_clock=first, to_clock=last)
            if query['clock_to'] is not None and query['clock_to'] > last:
                raise RequestError(422, 'outside_window', from_clock=first, to_clock=last)
            bound = audit.bound_query(query, first, last)
            handle = uuid4().hex
            changes = {audit.window_key(handle): {
                'from_revision': base['revision'], 'from_clock': base['clock'],
                'to_revision': self.revision, 'to_clock': authority.now, 'query': bound,
            }}
            self._commit(changes)
            return self._evaluate(handle, started)

    def window(self, handle, query):
        started = perf_counter()
        if query:
            raise RequestError(422, 'invalid_query')
        with self.lock:
            self._revision(handle)
            return self._evaluate(handle, started)

    def _revision(self, handle):
        if not isinstance(handle, str) or not audit.WINDOW_ID.fullmatch(handle):
            raise RequestError(422, 'invalid_view')
        row = self.state.get(audit.window_key(handle), self.revision)
        if row is None or row.value is None:
            raise RequestError(404, 'unknown_audit')
        return row.revision

    def _evaluate(self, handle, started):
        """Rebuild a window from its recorded bound and publish the result.

        The window row is immutable, so evaluating it again after a reopen or
        after new commits reproduces the same timeline and never leaks grants
        that took effect after the recorded upper bound.
        """
        row = self.state.get(audit.window_key(handle), self.revision)
        window = row.value
        query = audit.check_query(window['query'])
        events = self._events(window)
        result = audit.timeline(events, window, query)
        elapsed_ms = round((perf_counter() - started) * 1000, 3)
        if elapsed_ms > AUDIT_DEADLINE * 1000:
            raise RequestError(503, 'audit_deadline', elapsed_ms=elapsed_ms)
        return {'view': handle, 'query': window['query'], 'revision': window['to_revision'],
                'clock': window['to_clock'], 'window': {
                    'from': {'revision': window['from_revision'], 'clock': window['from_clock']},
                    'to': {'revision': window['to_revision'], 'clock': window['to_clock']}},
                'segments': result['segments'], 'truncated': result['truncated'],
                'next_start': result['next_start'], 'elapsed_ms': elapsed_ms}

    def _events(self, window):
        """Event rows visible at the window's recorded upper bound."""
        snapshot = Authority(self.state, window['to_revision'])
        events = [audit.event_row(row)
                  for row in snapshot.state.scan(window['to_revision'], audit.EVENT_PREFIX)]
        events.sort(key=lambda event: (event['revision'], event['order']))
        return events

    def inspect(self, arena=None, view=None):
        with self.lock:
            state = Authority(self.state, self.views.resolve(view, self.revision))
            return {'revision': state.revision, 'clock': state.now,
                    'grants': [grant.encode() for grant in state.grants(arena)]}

    def permit(self, ticket, arena, span):
        with self.lock:
            self.writable()
            return Authority(self.state, self.revision).permit(ticket, arena, span)

    def status(self):
        with self.lock:
            return {'revision': self.revision, 'durable': self.catalog.durable,
                    'runs': [run.info() for run in self.catalog.runs], 'writable': not self.blocked,
                    'views': len(self.views.pins), 'active_job': self.jobs.active,
                    'recovery': dict(self.recovery), 'active_versions': self.state.active.count,
                    'audit': dict(self.base) if self.base else None}

    def pin(self):
        with self.lock:
            return self.views.pin(self.revision)

    def unpin(self, view):
        with self.lock:
            return self.views.drop(view)

    def start(self, kind):
        with self.lock:
            self.writable()
            work = {'flush': self.maintenance.flush, 'compact': self.maintenance.compact}[kind]
            return self.jobs.submit(kind, work)

    def job(self, key):
        with self.lock:
            return self.jobs.get(key)
