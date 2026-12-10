import os
import re
from dataclasses import dataclass

from spurlatch.disk.frame import pack, read_frames
from spurlatch.disk.syncio import sync_directory, truncate_synced
from spurlatch.disk.transaction import deserialize, serialize
from spurlatch.errors import DamagedVolume

WAL_NAME = re.compile(r'tip-(\d{20})\.wal')


@dataclass(frozen=True)
class WalTip:
    start: int
    path: object

    def append(self, revision, rows):
        frame = pack(serialize(revision, rows))
        with self.path.open('ab') as handle:
            handle.write(frame)
            handle.flush()
            os.fsync(handle.fileno())


def tips(root):
    found = []
    for path in root.glob('tip-*.wal'):
        match = WAL_NAME.fullmatch(path.name)
        if not match:
            raise DamagedVolume('无效日志段名')
        found.append(WalTip(int(match[1]), path))
    return sorted(found, key=lambda tip: tip.start)


def new_tip(root, start):
    tip = WalTip(start, root / f'tip-{start:020d}.wal')
    with tip.path.open('xb') as handle:
        os.fsync(handle.fileno())
    sync_directory(root)
    return tip


def load_tip(tip, newest, expected):
    replayed = []
    removed = 0
    if tip.start != expected:
        raise DamagedVolume(f'日志段起点不连续：{tip.start}，预期 {expected}')
    with tip.path.open('r+b' if newest else 'rb') as handle:
        for offset, payload in read_frames(handle, newest):
            if payload is None:
                removed = os.fstat(handle.fileno()).st_size - offset
                truncate_synced(handle, offset)
                break
            revision, rows = deserialize(payload)
            if revision != expected:
                raise DamagedVolume(f'日志序号不连续：{revision}，预期 {expected}')
            replayed.extend(rows)
            expected += 1
    if not newest and expected == tip.start:
        raise DamagedVolume('封闭日志段为空')
    return replayed, expected, removed


def retire(root, active, durable):
    for tip in tips(root):
        if tip.start <= durable and tip != active:
            tip.path.unlink()
    sync_directory(root)
