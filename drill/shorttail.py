"""给最新 WAL 留一个“短尾”，模拟强退时未落完整的提交帧。

服务的帧格式是 ``SPW1 + 长度 + CRC32 + 载荷``（见 ``spurlatch/disk/frame.py``）。
强退（SIGKILL）本身保证没有完整提交会丢确认，但为了让“给最新日志留短尾”这件事
在演练里可重复、可核验，这里向最新活动 WAL 追加一个**只有帧头、载荷被截断**的
不完整帧。重开规则只允许末段的不完整尾帧截断：继任实例 ``reopen`` 会把该短尾
截掉，并在 ``/status`` 的 recovery 报告里给出 ``truncated_bytes``。

注意：绝不在封闭（已被清单引用）的段上制造短帧——那会按契约拒绝启动，不是
夜间接管要演练的情形。
"""
import os

from drill.common import now_ns, tail_of, write_jsonl

SHORT_TAIL = b'SPW1\x00\x00\x10\x00'   # 声明 4096 字节载荷但一个字节都没写


def latest_wal(volume_root):
    tips = sorted(volume_root.glob('tip-*.wal'))
    if not tips:
        raise FileNotFoundError(f'{volume_root} 下没有活动 WAL')
    return tips[-1]


def leave_short_tail(volume_root, events, context):
    wal = latest_wal(volume_root)
    before = wal.stat().st_size
    with wal.open('ab') as handle:
        handle.write(SHORT_TAIL)
        handle.flush()
        os.fsync(handle.fileno())
    after = wal.stat().st_size
    record = {'kind': 'short_tail_left', 'ts_ns': now_ns(), 'context': context,
              'wal': str(wal), 'size_before': before, 'size_after': after,
              'appended_bytes': len(SHORT_TAIL), 'appended_hex': SHORT_TAIL.hex(),
              'tail_hex': tail_of(wal, max_bytes=64).encode('utf-8', 'replace').hex()}
    write_jsonl(events, record)
    return record
