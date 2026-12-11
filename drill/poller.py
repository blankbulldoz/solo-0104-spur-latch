"""四路固定地址轮询客户端。

四个客户端线程始终只访问入口的固定地址，对同一交接子区间连续轮询。每轮各发
两次 ``/permit``：一次接手票（期望允许），一次原票（期望拒绝）。轮间等待
10ms。每个应答都用同一面墙钟记录：

* 应答时间（发送前与收到后两个时间戳）、耗时；
* 实际应答的实例身份（响应头 ``X-Instance-Id`` / ``X-Entry-Via``）；
* HTTP 状态、许可判定与拒绝原因；
* 失败与超时同样保留（http_code 为 null，带 error 文本）。

值班员据此既能核对“接手票允许、原票拒绝”有没有被错放，也能按实例身份切变
算出每次接管的空窗。
"""
import threading
import time

from drill.common import (LATCH_PREFIX, POLL_CLIENTS, POLL_INTERVAL_S,
                          http_post, iso, now_ns, write_jsonl)

# 票种：接手票必须允许，原票必须拒绝。
DEAL_TICKET = 'deal'
ORIGINAL_TICKET = 'original'
EXPECTED_ALLOWED = {DEAL_TICKET: True, ORIGINAL_TICKET: False}


class Pollers:
    def __init__(self, entry_endpoint, arena, deal_span, deal_ticket, original_ticket,
                 events_path):
        self.entry = entry_endpoint
        self.arena = arena
        self.deal_span = deal_span                      # (start, end) 交接子区间
        self.tickets = {DEAL_TICKET: deal_ticket, ORIGINAL_TICKET: original_ticket}
        self.events_path = events_path
        self._stop = threading.Event()
        self._shared_phase = 'baseline'
        self._phase_lock = threading.Lock()
        self.threads = []
        self.counters = {index: 0 for index in range(POLL_CLIENTS)}
        self._counters_lock = threading.Lock()

    def set_phase(self, phase):
        with self._phase_lock:
            self._shared_phase = phase
        write_jsonl(self.events_path, {'kind': 'phase_marker', 'phase': phase,
                                       'ts_ns': now_ns(), 'ts_iso': iso(now_ns())})

    def _permit_payload(self, ticket):
        return {'ticket': ticket, 'arena': self.arena,
                'start': self.deal_span[0], 'end': self.deal_span[1]}

    def _one_request(self, client_id, round_no, kind):
        ticket = self.tickets[kind]
        sent_ns = now_ns()
        url = f'{self.entry.base}{LATCH_PREFIX}/permit'
        code, body, identity, via, error = http_post(url, self._permit_payload(ticket))
        recv_ns = now_ns()
        with self._phase_lock:
            phase = self._shared_phase
        record = {
            'kind': 'permit', 'ts_ns': recv_ns, 'ts_iso': iso(recv_ns),
            'sent_ns': sent_ns, 'latency_ms': round((recv_ns - sent_ns) / 1e6, 3),
            'phase': phase, 'client': client_id, 'round': round_no,
            'ticket_kind': kind, 'ticket': ticket,
            'http_code': code, 'identity': identity,
            'via': via, 'allowed': None, 'reason': None,
            'expected_allowed': EXPECTED_ALLOWED[kind],
            'verdict_ok': None, 'error': error,
        }
        if isinstance(body, dict):
            record['allowed'] = body.get('allowed')
            record['reason'] = body.get('reason')
            record['revision'] = body.get('revision')
            record['clock'] = body.get('clock')
        # verdict_ok 只对成功返回（200）的许可判定评估；503/超时不算错放，单列。
        if code == 200 and isinstance(body, dict) and 'allowed' in body:
            record['verdict_ok'] = (body['allowed'] == EXPECTED_ALLOWED[kind])
        write_jsonl(self.events_path, record)

    def _client_loop(self, client_id):
        round_no = 0
        while not self._stop.is_set():
            round_no += 1
            # 每轮先查接手票再查原票；任一失败都记录但不中断轮询。
            self._one_request(client_id, round_no, DEAL_TICKET)
            if self._stop.is_set():
                break
            self._one_request(client_id, round_no, ORIGINAL_TICKET)
            with self._counters_lock:
                self.counters[client_id] = round_no
            # 轮间等待 10ms，用 Event.wait 以便 stop 能及时唤醒。
            if self._stop.wait(POLL_INTERVAL_S):
                break

    def start(self):
        for index in range(POLL_CLIENTS):
            thread = threading.Thread(
                target=self._client_loop, args=(index,),
                name=f'poller-{index}', daemon=True)
            thread.start()
            self.threads.append(thread)
        write_jsonl(self.events_path, {'kind': 'pollers_start', 'ts_ns': now_ns(),
                                       'clients': POLL_CLIENTS,
                                       'interval_ms': POLL_INTERVAL_S * 1000,
                                       'entry': f'{self.entry.host}:{self.entry.port}'})

    def stop(self):
        self._stop.set()
        for thread in self.threads:
            thread.join(timeout=5)
        write_jsonl(self.events_path, {'kind': 'pollers_stop', 'ts_ns': now_ns(),
                                       'rounds_per_client': dict(self.counters)})

    def run_for(self, seconds):
        """供阶段化演练使用：跑满给定秒数后返回（不停止线程）。"""
        time.sleep(seconds)
