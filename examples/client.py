import json
import os
import select
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class Service:
    def __init__(self, root):
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'spurlatch', '--port', '0', '--volume', str(root)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            if not select.select([self.process.stdout], [], [], 5)[0]:
                raise TimeoutError('启动超时')
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError(f'无法启动，退出码 {self.process.wait(timeout=2)}')
            self.port = int(line.rsplit(b':', 1)[1])
        except BaseException:
            self.close(kill=True)
            raise
        finally:
            self.process.stdout.close()

    def close(self, kill=False):
        if self.process.poll() is None:
            if kill:
                self.process.kill()
            else:
                self.process.terminate()
        self.process.wait(timeout=6)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def call(self, path, body=None, expected=200):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f'http://127.0.0.1:{self.port}/latch/v1/{path}', data,
                          {'Content-Type': 'application/json'} if data else {})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            result = json.load(response)
            if response.code != expected:
                raise RuntimeError(f'{path}: {response.code}, expected {expected}: {result}')
        return result

    def grant(self, start, end, owner='折返', arena='斜轨', until=20, expected=200):
        reply = self.call('obtain', dict(arena=arena, owner=owner, start=start, end=end, until=until), expected)
        return reply['grant'] if expected == 200 else reply

    def grants(self, **query):
        return self.call(f'grants?{urlencode(query)}')

    def permit(self, grant, start=None, end=None, mode=None):
        body = dict(ticket=grant['ticket'], arena=grant['arena'],
                    start=grant['start'] if start is None else start,
                    end=grant['end'] if end is None else end)
        if mode is not None:
            body['mode'] = mode
        return self.call('permit', body)

    def prefix(self, grant, start, end, **extra):
        body = dict(ticket=grant['ticket'], arena=grant['arena'], start=start, end=end,
                    mode='prefix', **extra)
        return self.call('permit', body)

    def recheck(self, ticket, arena, start, end, revision, clock, mode='prefix'):
        return self.call('permit/recheck', dict(ticket=ticket, arena=arena, start=start, end=end,
                                                revision=revision, clock=clock, mode=mode))

    def job(self, kind):
        key = self.call(kind, {}, 202)['job']
        return self.wait(key)

    def wait(self, key):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            row = self.call(f'jobs/{key}')
            if row['state'] == 'completed':
                return row['result']
            if row['state'] == 'failed':
                raise RuntimeError(row)
            time.sleep(0.005)
        raise TimeoutError('维护未在窗口内完成')


def add_bytes(path, data):
    with path.open('ab') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
