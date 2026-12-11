"""SpurLatch 恢复验收套件（自动复跑）。

三个现场共用同一套起点夹具：4 个不可变段、共 128 张活动票，
并在交接前固定旧读视图、完成下一笔交接、在进程退出前落盘确认回执。

- normal   正常重开：已确认交接帧完整重放，旧票拒绝、接手票许可。
- short    最新 WAL 短尾：只截断末段不完整尾帧，保住最后确认的交接，
           不产生半张新票；第二次重开 truncated_bytes 必须为 0。
- disorder 最新 WAL 中存在完整但序号失序的事务：进程必须以退出码 2
           确定拒绝，HTTP 就绪端点从未开放，且失败启动不得改写 WAL。

每项计量都实际采集：
- 启动被测进程（Popen 时刻）到首次 ``GET /ready`` 200 且 ready=true，
  或到进程确定退出（拒绝）的单调钟墙钟；阈值默认 2000 ms。
- 成功恢复进程从启动到就绪的峰值常驻内存：内核 VmHWM 加 5 ms 采样
  VmRSS 的最大值；阈值默认 96 MiB。

任何计量失约或断言失败都会让本进程以非零码退出。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PREFIX = '/latch/v1'
WAL_NAME = re.compile(r'tip-(\d{20})\.wal\Z')

DEFAULT_STARTUP_LIMIT_MS = 2000.0
DEFAULT_RSS_LIMIT_MIB = 96.0


# ---------------------------------------------------------------------------
# 小型断言与报告收集
# ---------------------------------------------------------------------------

class SceneFailure(Exception):
    """场景内硬断言失败，本场景终止并记为 fail。"""


@dataclass
class Checklist:
    scene: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    measurements: dict[str, Any] = field(default_factory=dict)
    observations: dict[str, Any] = field(default_factory=dict)
    injections: dict[str, Any] = field(default_factory=dict)

    def check(self, name: str, ok: bool, detail: Any = None) -> bool:
        row = {'name': name, 'ok': bool(ok)}
        if detail is not None:
            row['detail'] = detail
        self.checks.append(row)
        return bool(ok)

    def require(self, name: str, ok: bool, detail: Any = None) -> None:
        if not self.check(name, ok, detail):
            raise SceneFailure(f'{self.scene}: {name} 失败: {json.dumps(detail, ensure_ascii=False, default=str)[:500]}')

    @property
    def passed(self) -> bool:
        return all(row['ok'] for row in self.checks)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    tmp = path.with_name(path.name + '.tmp')
    with tmp.open('w', encoding='utf-8') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


# ---------------------------------------------------------------------------
# 独立 Linux 卷选择
# ---------------------------------------------------------------------------

def mount_info(path: Path) -> dict[str, str]:
    """返回路径所在挂载点的 fstype/源设备（解析 /proc/self/mountinfo）。"""
    target = str(path.resolve())
    best: tuple[int, str, str, str] | None = None
    try:
        for line in Path('/proc/self/mountinfo').read_text(encoding='utf-8').splitlines():
            left, _, right = line.partition(' - ')
            fields = left.split(' ')
            if len(fields) < 5:
                continue
            mount_point = fields[4]
            tail = right.split(' ')
            fstype = tail[0] if tail else '?'
            source = tail[1] if len(tail) > 1 else '?'
            candidate = mount_point.rstrip('/') or '/'
            if target == candidate or target.startswith(candidate + '/'):
                if best is None or len(candidate) > best[0]:
                    best = (len(candidate), candidate, fstype, source)
    except OSError:
        pass
    if best is None:
        return {'mount_point': '/', 'fstype': 'unknown', 'source': 'unknown'}
    _, mount_point, fstype, source = best
    return {'mount_point': mount_point, 'fstype': fstype, 'source': source}


def choose_volume_base(override: str | None) -> tuple[Path, dict[str, Any]]:
    """挑选一个与仓库工作区分离的可写 Linux 文件系统作为验收卷根。

    优先级：显式参数 -> SPUR_ACCEPT_VOLUME_ROOT -> /dev/shm(tmpfs) -> 系统临时目录。
    无挂载权限的容器里 /dev/shm 本身就是独立的 tmpfs 卷；若运行环境提供了
    专用挂载卷，可用参数或环境变量指向它。
    """
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    env_root = os.environ.get('SPUR_ACCEPT_VOLUME_ROOT')
    if env_root:
        candidates.append(Path(env_root).expanduser())
    candidates.append(Path('/dev/shm/spur-latch-acceptance'))
    candidates.append(Path(tempfile_gettempdir()) / 'spur-latch-acceptance')

    repo_dev = REPO_ROOT.stat().st_dev
    errors = []
    for base in candidates:
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / '.spur-accept-probe'
            with probe.open('wb') as handle:
                handle.write(b'spur-latch-acceptance-probe')
                handle.flush()
                os.fsync(handle.fileno())
            probe.unlink()
            st = base.stat()
            info = mount_info(base)
            info.update({'path': str(base), 'st_dev': st.st_dev,
                        'repo_st_dev': repo_dev,
                        'separate_from_repo': st.st_dev != repo_dev})
            return base, info
        except OSError as exc:
            errors.append(f'{base}: {exc}')
    raise RuntimeError('没有可用的独立卷根目录：' + '; '.join(errors))


def tempfile_gettempdir() -> str:
    import tempfile
    return tempfile.gettempdir()


def prepare_work_dir(volume_base: Path, work_dir: str | None) -> Path:
    if work_dir:
        run_dir = Path(work_dir).expanduser()
        run_dir.mkdir(parents=True, exist_ok=True)
        scenes = run_dir / 'scenes'
        if scenes.exists():
            shutil.rmtree(scenes)
        scenes.mkdir(parents=True)
        return run_dir
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    run_dir = volume_base / f'run-{stamp}-{os.getpid()}-{time.time_ns() % 1_000_000:06d}'
    (run_dir / 'scenes').mkdir(parents=True)
    return run_dir


def snapshot_volume(root: Path) -> list[dict[str, Any]]:
    import hashlib
    rows = []
    for path in sorted(p for p in root.rglob('*') if p.is_file()):
        data = path.read_bytes()
        rows.append({'path': str(path.relative_to(root)), 'size': len(data),
                      'sha256': hashlib.sha256(data).hexdigest()})
    return rows


def newest_wal(root: Path) -> Path:
    found = [p for p in root.glob('tip-*.wal') if WAL_NAME.fullmatch(p.name)]
    if not found:
        raise FileNotFoundError(f'{root} 下没有 tip-*.wal')
    return sorted(found, key=lambda p: int(WAL_NAME.fullmatch(p.name).group(1)))[-1]


def append_fsynced(path: Path, data: bytes) -> None:
    with path.open('ab') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


# ---------------------------------------------------------------------------
# 真实 HTTP 调用
# ---------------------------------------------------------------------------

def http_request(port: int, method: str, path: str,
                 body: dict[str, Any] | None = None, timeout: float = 5.0
                 ) -> tuple[int, Any]:
    url = f'http://127.0.0.1:{port}{PREFIX}{path}'
    data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
    headers = {'Content-Type': 'application/json; charset=utf-8'} if data is not None else {}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            payload = json.loads(raw.decode('utf-8')) if raw else {}
            return response.status, payload
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        raw = exc.read()
        try:
            payload = json.loads(raw.decode('utf-8')) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {'_raw': raw.decode('utf-8', 'replace')}
        return exc.code, payload


def wait_job(port: int, job: str, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, body = http_request(port, 'GET', f'/jobs/{urllib.parse.quote(job)}')
        state = body.get('state')
        if state == 'completed':
            return body.get('result') or {}
        if state == 'failed':
            raise SceneFailure(f'维护任务 {job} 失败: {json.dumps(body, ensure_ascii=False)[:400]}')
        time.sleep(0.01)
    raise SceneFailure(f'维护任务 {job} 未在 {timeout}s 内完成')


# ---------------------------------------------------------------------------
# 被测进程监督：计时 + 峰值 RSS 实测 + 日志/回执证据
# ---------------------------------------------------------------------------

_ACTIVE: set['MeasuredProcess'] = set()
_ACTIVE_LOCK = threading.Lock()


def _atexit_cleanup() -> None:
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE)
    for proc in procs:
        proc.stop(kill=True)


import atexit  # noqa: E402

atexit.register(_atexit_cleanup)


def read_proc_status(pid: int) -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        with Path(f'/proc/{pid}/status').open('r', encoding='ascii') as handle:
            for line in handle:
                if line.startswith(('VmRSS:', 'VmHWM:', 'VmPeak:')):
                    parts = line.split()
                    if len(parts) >= 2:
                        info[parts[0].rstrip(':')] = int(parts[1])  # kB
    except OSError:
        return {}
    return info


class MeasuredProcess:
    """启动真实 ``python -m spurlatch`` 子进程并计量就绪/拒绝时延与 RSS。"""

    def __init__(self, name: str, volume: Path, evidence_dir: Path):
        self.name = name
        self.volume = Path(volume)
        self.evidence_dir = Path(evidence_dir)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.stdout_path = self.evidence_dir / f'{name}.stdout.log'
        self.stderr_path = self.evidence_dir / f'{name}.stderr.log'
        self._stdout_file = self.stdout_path.open('wb')
        self._stderr_file = self.stderr_path.open('wb')
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self._banner_seen = threading.Event()
        self._reader: threading.Thread | None = None
        self._rss_thread: threading.Thread | None = None
        self._rss_stop = threading.Event()
        self.sampled_rss_max_kb = 0
        self.vm_hwm_kb = 0
        self.t0_ns: int | None = None
        self.ready_ms: float | None = None
        self.reject_ms: float | None = None
        self.outcome: str | None = None  # ready | refused | timeout
        self.exit_code: int | None = None
        self.peak_rss_kb: int | None = None
        self._closed = False
        with _ACTIVE_LOCK:
            _ACTIVE.add(self)

    # -- 生命周期 ---------------------------------------------------------
    def start(self) -> 'MeasuredProcess':
        self.volume.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env['PYTHONPATH'] = str(REPO_ROOT) + os.pathsep + env.get('PYTHONPATH', '')
        self.t0_ns = time.perf_counter_ns()
        self.proc = subprocess.Popen(
            [sys.executable, '-m', 'spurlatch',
             '--host', '127.0.0.1', '--port', '0',
             '--volume', str(self.volume)],
            cwd=str(REPO_ROOT), env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=self._stderr_file,
        )
        self._reader = threading.Thread(target=self._read_stdout, name=f'{self.name}-stdout', daemon=True)
        self._reader.start()
        self._rss_thread = threading.Thread(target=self._sample_rss, name=f'{self.name}-rss', daemon=True)
        self._rss_thread.start()
        return self

    def _read_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        # 横幅形如「岔栓监听 127.0.0.1:39859」；只锚定 ASCII 地址与端口，
        # 避免对中文横幅做脆弱的字节手工编码。
        banner = re.compile(rb'127\.0\.0\.1:(\d+)')
        try:
            for raw in self.proc.stdout:
                self._stdout_file.write(raw)
                self._stdout_file.flush()
                match = banner.search(raw)
                if match and self.port is None:
                    self.port = int(match.group(1))
                    self._banner_seen.set()
        except (OSError, ValueError):
            pass

    def _sample_rss(self) -> None:
        while not self._rss_stop.is_set():
            assert self.proc is not None
            info = read_proc_status(self.proc.pid)
            if info:
                self.sampled_rss_max_kb = max(self.sampled_rss_max_kb, info.get('VmRSS', 0))
                self.vm_hwm_kb = max(self.vm_hwm_kb, info.get('VmHWM', 0))
            if self.proc.poll() is not None:
                info = read_proc_status(self.proc.pid)
                if info:
                    self.sampled_rss_max_kb = max(self.sampled_rss_max_kb, info.get('VmRSS', 0))
                    self.vm_hwm_kb = max(self.vm_hwm_kb, info.get('VmHWM', 0))
                break
            time.sleep(0.005)

    def _finalize_metrics(self) -> None:
        self._rss_stop.set()
        if self._rss_thread is not None:
            self._rss_thread.join(timeout=1.0)
        if self.proc is not None and self.proc.poll() is None:
            info = read_proc_status(self.proc.pid)
            if info:
                self.vm_hwm_kb = max(self.vm_hwm_kb, info.get('VmHWM', 0))
                self.sampled_rss_max_kb = max(self.sampled_rss_max_kb, info.get('VmRSS', 0))
        self.peak_rss_kb = max(self.sampled_rss_max_kb, self.vm_hwm_kb) or None

    def await_outcome(self, limit_ms: float) -> str:
        """等待首次可写就绪或进程确定拒绝；返回 ready/refused/timeout。"""
        assert self.t0_ns is not None
        deadline_ns = self.t0_ns + int(limit_ms * 1_000_000)
        while True:
            assert self.proc is not None
            rc = self.proc.poll()
            if rc is not None:
                self.exit_code = rc
                self.reject_ms = (time.perf_counter_ns() - self.t0_ns) / 1_000_000.0
                self.outcome = 'refused'
                self._finalize_metrics()
                return self.outcome
            if self.port is not None:
                try:
                    status, body = http_request(self.port, 'GET', '/ready', timeout=0.5)
                except OSError:
                    status, body = 0, {}
                if status == 200 and isinstance(body, dict) and body.get('ready') is True:
                    self.ready_ms = (time.perf_counter_ns() - self.t0_ns) / 1_000_000.0
                    self.outcome = 'ready'
                    self._finalize_metrics()
                    return self.outcome
            if time.perf_counter_ns() >= deadline_ns:
                self.outcome = 'timeout'
                self._finalize_metrics()
                return self.outcome
            time.sleep(0.002)

    def stop(self, kill: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        self._rss_stop.set()
        if self.proc is not None and self.proc.poll() is None:
            if kill:
                self.proc.kill()
            else:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self._reader is not None:
            self._reader.join(timeout=2.0)
        try:
            self._stdout_file.close()
            self._stderr_file.close()
        except OSError:
            pass
        with _ACTIVE_LOCK:
            _ACTIVE.discard(self)

    def __enter__(self) -> 'MeasuredProcess':
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop(kill=False)

    def stderr_text(self) -> str:
        try:
            return self.stderr_path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            return ''

    def metrics(self) -> dict[str, Any]:
        return {
            'role_name': self.name,
            'outcome': self.outcome,
            'port': self.port,
            'exit_code': self.exit_code,
            'ready_ms': round(self.ready_ms, 3) if self.ready_ms is not None else None,
            'reject_ms': round(self.reject_ms, 3) if self.reject_ms is not None else None,
            'peak_rss_kib': self.peak_rss_kb,
            'peak_rss_mib': round(self.peak_rss_kb / 1024.0, 2) if self.peak_rss_kb else None,
            'vm_hwm_kib': self.vm_hwm_kb or None,
            'sampled_rss_max_kib': self.sampled_rss_max_kb or None,
        }


def gate_ready_metrics(chk: Checklist, proc: MeasuredProcess, label: str,
                       max_startup_ms: float, max_rss_mib: float) -> dict[str, Any]:
    metrics = proc.metrics()
    elapsed = metrics['ready_ms']
    chk.check(f'{label}:startup_measured', elapsed is not None,
              {'ready_ms': elapsed, 'method': 'perf_counter around Popen->GET /ready 200'})
    chk.require(f'{label}:startup_within_{max_startup_ms:g}ms',
                elapsed is not None and elapsed <= max_startup_ms,
                {'measured_ms': elapsed, 'limit_ms': max_startup_ms})
    peak_kb = metrics['peak_rss_kib']
    limit_kb = int(max_rss_mib * 1024)
    chk.check(f'{label}:rss_measured', peak_kb is not None,
              {'peak_rss_kib': peak_kb, 'vm_hwm_kib': metrics['vm_hwm_kib'],
               'sampled_rss_max_kib': metrics['sampled_rss_max_kib'],
               'method': '/proc/<pid>/status VmHWM + 5ms VmRSS sample'})
    chk.require(f'{label}:peak_rss_below_{max_rss_mib:g}MiB',
                peak_kb is not None and peak_kb < limit_kb,
                {'peak_rss_mib': metrics['peak_rss_mib'], 'limit_mib': max_rss_mib,
                 'peak_rss_kib': peak_kb, 'limit_kib': limit_kb})
    chk.measurements[label] = metrics
    return metrics


def gate_refusal_timing(chk: Checklist, proc: MeasuredProcess, label: str,
                        max_startup_ms: float) -> dict[str, Any]:
    metrics = proc.metrics()
    elapsed = metrics['reject_ms']
    chk.check(f'{label}:refusal_timing_measured', elapsed is not None, metrics)
    chk.require(f'{label}:determined_refusal_within_{max_startup_ms:g}ms',
                elapsed is not None and elapsed <= max_startup_ms,
                {'reject_ms': elapsed, 'limit_ms': max_startup_ms})
    chk.require(f'{label}:exit_code_2', proc.exit_code == 2,
                {'exit_code': proc.exit_code, 'stderr_tail': proc.stderr_text()[-800:]})
    chk.measurements[label] = metrics
    return metrics
