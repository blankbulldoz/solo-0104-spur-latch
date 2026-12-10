import re
from dataclasses import dataclass
from uuid import uuid4

from spurlatch.disk.encode import decode, digest, encode
from spurlatch.disk.index import VersionIndex
from spurlatch.disk.row import Row
from spurlatch.disk.syncio import atomic_bytes
from spurlatch.errors import DamagedVolume

SEGMENT = re.compile(r'tier-[a-f0-9]{32}\.sst')
SHA = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True)
class Segment:
    name: str
    sha256: str
    bytes: int
    index: VersionIndex

    def reference(self):
        return {'name': self.name, 'sha256': self.sha256}

    def info(self):
        return {**self.reference(), 'bytes': self.bytes, 'versions': self.index.count}


def write_segment(root, rows):
    name = f'tier-{uuid4().hex}.sst'
    payload = b''.join(encode(row.encode()) + b'\n' for row in rows)
    index = VersionIndex(rows)
    atomic_bytes(root / name, payload)
    return Segment(name, digest(payload), len(payload), index)


def read_segment(root, ref, durable):
    if not isinstance(ref, dict) or set(ref) != {'name', 'sha256'}:
        raise DamagedVolume('无效段引用')
    name, checksum = ref['name'], ref['sha256']
    if not isinstance(name, str) or not SEGMENT.fullmatch(name):
        raise DamagedVolume('无效段名')
    if not isinstance(checksum, str) or not SHA.fullmatch(checksum):
        raise DamagedVolume('无效段指纹')
    try:
        payload = (root / name).read_bytes()
        if digest(payload) != checksum:
            raise DamagedVolume(f'段指纹不符：{name}')
        if payload and not payload.endswith(b'\n'):
            raise DamagedVolume(f'段尾不完整：{name}')
        rows = [Row.decode(decode(line)) for line in payload.split(b'\n')[:-1]]
    except (OSError, UnicodeError, ValueError) as exc:
        raise DamagedVolume(f'不可读段：{name}') from exc
    keys = [(row.key, row.revision) for row in rows]
    if any(row.revision > durable for row in rows) or any(a >= b for a, b in zip(keys, keys[1:])):
        raise DamagedVolume(f'段顺序或水位不合法：{name}')
    return Segment(name, checksum, len(payload), VersionIndex(rows))
