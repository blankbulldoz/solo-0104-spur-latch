"""夜间岔栓接管/回退演练的公共配置与工具。

全部实现只使用 Python 标准库，可用 ``python3 -I -m drill.run_drill`` 复跑。
时间记录统一使用同一面墙钟 :func:`time.time_ns`（CLOCK_REALTIME，纳秒），
轮询应答、网关裁决、编排事件都带同一时钟下的时间戳，便于事后对账。
"""
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

# ---- 卷布局：4 个段、每段 32 张活动票，共 128 张 -----------------------------
SEGMENTS = 4
TICKETS_PER_SEGMENT = 32
BYTES_PER_TICKET = 16
SEGMENT_BYTES = TICKETS_PER_SEGMENT * BYTES_PER_TICKET          # 512
TOTAL_TICKETS = SEGMENTS * TICKETS_PER_SEGMENT                  # 128
ARENA = '斜轨'
OLD_OWNER = '折返'
NEW_OWNER = '北槽'
# 期限取很大的逻辑时钟值，保证整个演练期间 128 张票始终活动。
TICKET_UNTIL = 10_000_000

# ---- 交接子区间：段 0 内票号索引 8 的源票跨度 [128,144) ----------------------
# 该跨度是段 [0,512) 与整个设备域的一个子区间；整票交接不产生残片，
# 活动票数量 1→1 守恒，接管时刻卷上仍精确保持 128 张活动票。
DEAL_SOURCE_INDEX = 8
DEAL_START = DEAL_SOURCE_INDEX * BYTES_PER_TICKET                  # 128
DEAL_END = DEAL_START + BYTES_PER_TICKET                           # 144

# ---- 轮询与接管计时约束 ------------------------------------------------------
POLL_CLIENTS = 4
POLL_INTERVAL_S = 0.010          # 每轮之间等待 10 毫秒
REQUEST_TIMEOUT_S = 2.0
GAP_LIMIT_S = 2.0                # 接管空窗不得超过 2 秒
PROBE_INTERVAL_S = 0.05          # 入口对后端 /ready 的探查间隔
PROBE_TIMEOUT_S = 0.3

LATCH_PREFIX = '/latch/v1'
WORKSPACE = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int

    @property
    def base(self):
        return f'http://{self.host}:{self.port}'


def now_ns():
    """同一面墙钟（CLOCK_REALTIME 纳秒），演练内所有时间戳都取自这里。"""
    return time.time_ns()


def iso(ts_ns):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(ts_ns / 1e9)) + \
        f'.{ts_ns % 1_000_000_000:09d}'


def free_port(host='127.0.0.1'):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return sock.getsockname()[1]


def http_post(url, payload, timeout=REQUEST_TIMEOUT_S):
    """对 latch 服务发 POST。

    返回 (HTTP 状态码或 None, 响应字典或 None, 后端实例身份 X-Instance-Id,
    入口经转手 X-Entry-Via, 错误文本)。
    """
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url, data=data, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode('utf-8'))
            return (response.code, body, response.headers.get('X-Instance-Id'),
                    response.headers.get('X-Entry-Via'), None)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode('utf-8'))
        except Exception:
            body = None
        return (exc.code, body, exc.headers.get('X-Instance-Id'),
                exc.headers.get('X-Entry-Via'), None)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, None, None, None, f'{type(exc).__name__}: {exc}'


def http_get(url, timeout=PROBE_TIMEOUT_S):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return (response.code, json.loads(response.read().decode('utf-8')),
                    response.headers.get('X-Instance-Id'),
                    response.headers.get('X-Entry-Via'), None)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode('utf-8'))
        except Exception:
            body = None
        return (exc.code, body, exc.headers.get('X-Instance-Id'),
                exc.headers.get('X-Entry-Via'), None)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, None, None, None, f'{type(exc).__name__}: {exc}'


def write_jsonl(path, record):
    line = json.dumps(record, ensure_ascii=False, separators=(',', ':'))
    with Path(path).open('a', encoding='utf-8') as handle:
        handle.write(line + '\n')
        handle.flush()
        os.fsync(handle.fileno())


def write_json_atomic(path, payload):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def environment_record():
    return {
        'python': sys.version.replace('\n', ' '),
        'executable': sys.executable,
        'platform': platform.platform(),
        'machine': platform.machine(),
        'kernel': platform.release(),
        'cwd': str(Path.cwd()),
        'entry_cli': [sys.executable, '-I', '-m', 'drill.run_drill'],
        'server_argv_template': [sys.executable, '-m', 'spurlatch', '--host', '127.0.0.1',
                                 '--port', '<port>', '--volume', '<volume>',
                                 '--instance-id', '<id>'],
    }


def spawn_server(volume_root, endpoint, instance_id, log_path):
    """按真实夜间接管的方式启动一个 latch 实例，stdout/stderr 落同一个日志文件。"""
    log = Path(log_path).open('ab')
    argv = [sys.executable, '-m', 'spurlatch', '--host', endpoint.host,
            '--port', str(endpoint.port), '--volume', str(volume_root),
            '--instance-id', instance_id]
    proc = subprocess.Popen(argv, cwd=str(WORKSPACE), stdout=log, stderr=subprocess.STDOUT)
    return proc, argv, log


def tail_of(path, max_bytes=2000):
    path = Path(path)
    if not path.exists():
        return ''
    raw = path.read_bytes()[-max_bytes:]
    return raw.decode('utf-8', errors='replace')
