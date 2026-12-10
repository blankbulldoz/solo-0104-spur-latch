from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from spurlatch.errors import RequestError


class Jobs:
    """Tracks one disk publisher and the most recent completed requests."""

    def __init__(self, lock):
        self.lock = lock
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='spur-publish')
        self.records = {}
        self.active = None

    def submit(self, kind, work):
        if self.active is not None:
            raise RequestError(409, 'maintenance_busy', job=self.active)
        job = uuid4().hex
        self.records[job] = {'job': job, 'kind': kind, 'state': 'queued'}
        while len(self.records) > 64:
            del self.records[next(iter(self.records))]
        self.active = job
        self.executor.submit(self.run, job, work)
        return dict(self.records[job])

    def run(self, job, work):
        with self.lock:
            self.records[job]['state'] = 'running'
        try:
            result = work()
            outcome = {'state': 'completed', 'result': result}
        except Exception as exc:
            outcome = {'state': 'failed', 'error': str(exc)}
        with self.lock:
            self.records[job].update(outcome)
            self.active = None

    def get(self, job):
        if not isinstance(job, str) or job not in self.records:
            raise RequestError(404, 'unknown_job')
        return dict(self.records[job])

    def close(self):
        self.executor.shutdown(wait=True)
