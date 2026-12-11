"""latch 实例进程管理：就绪探测、正常退让、强退、卷忙竞争。

一个实例就是 ``python -m spurlatch`` 子进程，独占卷锁（``spur.guard`` 上的
``flock``）。第二个进程挂同一卷时服务以退出码 2 报“卷忙”，这正是夜间竞争实例
会遇到的行为，本模块把它原样暴露给演练编排。
"""
import signal
import subprocess
import time

from drill.common import Endpoint, http_get, now_ns, spawn_server, tail_of, write_jsonl

READY_DEADLINE_S = 8.0


class Instance:
    def __init__(self, name, volume_root, endpoint, run_dir):
        self.name = name
        self.volume_root = volume_root
        self.endpoint = endpoint
        self.log_path = run_dir / 'instances' / f'{name}.log'
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.proc = None
        self.argv = None
        self._log_handle = None
        self.started_ns = None
        self.stopped_ns = None

    # -- 生命周期 -------------------------------------------------------------
    def start(self, events, expect_ready=True):
        self.started_ns = now_ns()
        self.proc, self.argv, self._log_handle = spawn_server(
            self.volume_root, self.endpoint, self.name, self.log_path)
        write_jsonl(events, {'kind': 'instance_start', 'instance': self.name,
                             'ts_ns': self.started_ns, 'pid': self.proc.pid,
                             'endpoint': f'{self.endpoint.host}:{self.endpoint.port}',
                             'log': str(self.log_path), 'argv': self.argv})
        if expect_ready:
            self.wait_ready(events)
        return self

    def wait_ready(self, events, deadline_s=READY_DEADLINE_S):
        """轮询后端 /ready，直到 200；超时抛 TimeoutError。"""
        url = f'{self.endpoint.base}/latch/v1/ready'
        deadline = time.monotonic() + deadline_s
        attempts = 0
        while time.monotonic() < deadline:
            attempts += 1
            code, body, identity, _via, error = http_get(url, timeout=0.5)
            if code == 200:
                write_jsonl(events, {'kind': 'instance_ready', 'instance': self.name,
                                     'ts_ns': now_ns(), 'attempts': attempts,
                                     'ready_body': body, 'identity': identity})
                return body
            if self.proc.poll() is not None:
                raise RuntimeError(f'{self.name} 已退出，退出码 {self.proc.returncode}，'
                                   f'日志尾：{tail_of(self.log_path)}')
            time.sleep(0.03)
        raise TimeoutError(f'{self.name} 在 {deadline_s}s 内未就绪')

    def stop_graceful(self, events):
        """正常退让：SIGTERM，服务走 server.shutdown 后释放卷锁。"""
        return self._stop(events, signal.SIGTERM, 'graceful')

    def stop_force(self, events):
        """强退：SIGKILL，进程没有机会清理，卷锁随 fd 关闭由内核释放。"""
        return self._stop(events, signal.SIGKILL, 'force')

    def _stop(self, events, sig, mode):
        if self.proc is None or self.proc.poll() is not None:
            return None
        self.proc.send_signal(sig)
        try:
            self.proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=6)
        self.stopped_ns = now_ns()
        if self._log_handle:
            self._log_handle.close()
            self._log_handle = None
        write_jsonl(events, {'kind': 'instance_stop', 'instance': self.name, 'mode': mode,
                             'signal': int(sig), 'ts_ns': self.stopped_ns,
                             'exit_code': self.proc.returncode})
        return self.proc.returncode

    def poll(self):
        return self.proc.poll() if self.proc else None

    def is_alive(self):
        return self.proc is not None and self.proc.poll() is None

    def __repr__(self):
        return f'Instance({self.name}, {self.endpoint.base}, alive={self.is_alive()})'


def compete_for_volume(volume_root, run_dir, events, name='contender'):
    """竞争实例：明知卷被占用仍挂同一卷启动，必须拿到退出码 2（卷忙）。

    返回 (退出码, 日志全文)。整个过程中不动入口注册表，入口继续把流量交给
    现任实例。
    """
    endpoint = Endpoint('127.0.0.1', 0)  # 端口在拿卷锁之前不会真正服务
    victim = Instance(name, volume_root, endpoint, run_dir)
    victim.start(events, expect_ready=False)
    try:
        victim.proc.wait(timeout=READY_DEADLINE_S)
    except Exception:
        victim.stop_force(events)
        raise
    victim._log_handle.close()
    victim._log_handle = None
    code = victim.proc.returncode
    log_text = tail_of(victim.log_path, max_bytes=4000)
    write_jsonl(events, {'kind': 'contender_exit', 'instance': name,
                         'ts_ns': now_ns(), 'exit_code': code, 'log_tail': log_text})
    return code, log_text
