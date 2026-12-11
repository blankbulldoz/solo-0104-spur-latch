from pathlib import Path
from threading import RLock

from spurlatch.disk.locking import VolumeLock
from spurlatch.disk.replay import reopen
from spurlatch.disk.transaction import make_rows
from spurlatch.domain.authority import Authority
from spurlatch.domain.views import Views
from spurlatch.errors import RequestError
from spurlatch.jobs import Jobs
from spurlatch.maintenance import Maintenance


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

    def change(self, operation, *args):
        with self.lock:
            self.writable()
            changes, result = operation(Authority(self.state, self.revision), *args)
            if not changes:
                return {'revision': self.revision, **result}
            revision = self.revision + 1
            rows = make_rows(revision, changes)
            try:
                self.wal.append(revision, rows)
            except OSError as exc:
                self.blocked = True
                raise RequestError(503, 'commit_uncertain') from exc
            self.state.active.extend(rows)
            self.revision = revision
            return {'revision': revision, **result}

    def receipts(self, job=None, arena=None):
        with self.lock:
            state = Authority(self.state, self.revision)
            if job is not None:
                receipt = state.receipt(job)
                if receipt is None:
                    raise RequestError(404, 'unknown_receipt')
                return {'revision': state.revision, 'clock': state.now,
                        'receipts': [receipt.encode()]}
            return {'revision': state.revision, 'clock': state.now,
                    'receipts': [receipt.encode() for receipt in state.receipts(arena)]}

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
                    'recovery': dict(self.recovery), 'active_versions': self.state.active.count}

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
