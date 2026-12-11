"""固定接流地址上的入口代理。

调用方整个演练只认这一个地址（默认 127.0.0.1:9010）。入口每 50ms 探查一次
注册表指向的现任实例 ``/latch/v1/ready``：

* 后端就绪：把请求原样转发，把后端响应（含 ``X-Instance-Id`` 实例身份）回给
  调用方，并在响应头追加 ``X-Entry-Via`` 记录经谁处理；
* 后端未就绪、无注册表或连接失败：入口直接回 503 ``backend_not_ready``，
  绝不把请求转给任何未就绪实例——接手失败时调用方拿到的是明确失败而不是
  错放的许可。

入口自己的每个裁决也用同一面墙钟记到 gateway 日志里。
"""
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from drill.common import (LATCH_PREFIX, PROBE_INTERVAL_S, Endpoint, http_get, iso,
                          now_ns, write_json_atomic, write_jsonl)


class Registry:
    """现任实例注册表。切换用原子替换写文件，入口按 mtime 热加载。"""

    def __init__(self, path):
        self.path = Path(path)
        self._mtime = 0
        self._cached = None

    def publish(self, instance, reason):
        payload = {'instance': instance.name, 'host': instance.endpoint.host,
                   'port': instance.endpoint.port, 'reason': reason,
                   'published_ns': now_ns()}
        write_json_atomic(self.path, payload)
        return payload

    def clear(self, reason):
        payload = {'instance': None, 'reason': reason, 'published_ns': now_ns()}
        write_json_atomic(self.path, payload)

    def current(self):
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._cached = None
            return None
        if mtime != self._mtime or self._cached is None:
            self._cached = json.loads(self.path.read_text(encoding='utf-8'))
            self._mtime = mtime
        return self._cached


class EntryGateway:
    def __init__(self, endpoint, registry, events):
        self.endpoint = endpoint
        self.registry = registry
        self.events = events
        self._stop = threading.Event()
        self._health = {}          # instance name -> (healthy, 最近探查 ns)
        self._lock = threading.Lock()
        self.httpd = None
        self._thread = None
        self._prober = None

    # -- 健康探查 -------------------------------------------------------------
    def _probe_loop(self):
        while not self._stop.wait(PROBE_INTERVAL_S):
            reg = self.registry.current()
            if not reg or not reg.get('instance'):
                continue
            name = reg['instance']
            target = Endpoint(reg['host'], reg['port'])
            code, body, identity, _via, error = http_get(
                f'{target.base}/latch/v1/ready', timeout=0.3)
            healthy = code == 200
            with self._lock:
                prior = self._health.get(name, (None, 0))[0]
                self._health[name] = (healthy, now_ns())
            if prior is not healthy:
                write_jsonl(self.events, {'kind': 'gateway_health', 'instance': name,
                                          'ts_ns': now_ns(), 'healthy': healthy,
                                          'http_code': code, 'error': error,
                                          'ready_body': body})

    def healthy_target(self):
        reg = self.registry.current()
        if not reg or not reg.get('instance'):
            return None, reg, 'no_published_instance'
        with self._lock:
            healthy, _ = self._health.get(reg['instance'], (False, 0))
        if not healthy:
            # 信任但验证：探查缓存之外再同步试一次，避免 50ms 粒度的滞后误判。
            code, _, _, _, _ = http_get(
                f"http://{reg['host']}:{reg['port']}/latch/v1/ready", timeout=0.3)
            healthy = code == 200
            with self._lock:
                self._health[reg['instance']] = (healthy, now_ns())
        if not healthy:
            return None, reg, 'backend_not_ready'
        return Endpoint(reg['host'], reg['port']), reg, None

    # -- HTTP 服务 ------------------------------------------------------------
    def start(self):
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # 静默，裁决另走结构化日志
                pass

            def _refuse(self, reg, reason):
                ts = now_ns()
                payload = json.dumps(
                    {'error': reason, 'published': reg, 'ts_ns': ts},
                    ensure_ascii=False).encode('utf-8')
                self.send_response(503)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(payload)))
                self.send_header('X-Entry-Via', 'gateway-refused')
                self.end_headers()
                self.wfile.write(payload)
                write_jsonl(gateway.events, {
                    'kind': 'gateway_refuse', 'ts_ns': ts, 'ts_iso': iso(ts),
                    'path': self.path, 'reason': reason, 'published': reg})

            def _proxy(self, target, reg):
                length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(length) if length else b''
                ts = now_ns()
                conn = http.client.HTTPConnection(target.host, target.port, timeout=2.0)
                try:
                    conn.request(self.command, self.path, body=body,
                                 headers={'Content-Type': self.headers.get('Content-Type',
                                                                            'application/json')})
                    upstream = conn.getresponse()
                    upstream_body = upstream.read()
                    identity = upstream.getheader('X-Instance-Id')
                    self.send_response(upstream.status)
                    self.send_header('Content-Type',
                                     upstream.getheader('Content-Type', 'application/json'))
                    self.send_header('Content-Length', str(len(upstream_body)))
                    self.send_header('X-Instance-Id', identity or 'unknown')
                    self.send_header('X-Entry-Via', reg['instance'])
                    self.end_headers()
                    self.wfile.write(upstream_body)
                except (OSError, http.client.HTTPException) as exc:
                    # 后端在 ready 复核之后失联：同样拒绝，绝不猜测式转发。
                    self._refuse(reg, f'upstream_unreachable: {type(exc).__name__}')
                    return
                finally:
                    conn.close()
                write_jsonl(gateway.events, {
                    'kind': 'gateway_forward', 'ts_ns': ts, 'ts_iso': iso(ts),
                    'path': self.path, 'upstream': reg['instance'],
                    'upstream_status': upstream.status, 'identity': identity})

            def do_POST(self):
                if not self.path.startswith(LATCH_PREFIX + '/'):
                    self._refuse(None, 'unknown_route')
                    return
                target, reg, reason = gateway.healthy_target()
                if target is None:
                    self._refuse(reg, reason)
                else:
                    self._proxy(target, reg)

            def do_GET(self):
                # 只代理 latch 接口；入口自身健康检查在 /entry/health。
                if self.path == '/entry/health':
                    payload = b'{"entry":"ok"}\n'
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if not self.path.startswith(LATCH_PREFIX + '/'):
                    self._refuse(None, 'unknown_route')
                    return
                target, reg, reason = gateway.healthy_target()
                if target is None:
                    self._refuse(reg, reason)
                else:
                    self._proxy(target, reg)

        self.httpd = ThreadingHTTPServer((self.endpoint.host, self.endpoint.port), Handler)
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        kwargs={'poll_interval': 0.05}, daemon=True)
        self._prober = threading.Thread(target=self._probe_loop, daemon=True)
        self._thread.start()
        self._prober.start()
        write_jsonl(self.events, {'kind': 'gateway_start', 'ts_ns': now_ns(),
                                  'endpoint': f'{self.endpoint.host}:{self.endpoint.port}'})

    def stop(self):
        self._stop.set()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=3)
        write_jsonl(self.events, {'kind': 'gateway_stop', 'ts_ns': now_ns()})
