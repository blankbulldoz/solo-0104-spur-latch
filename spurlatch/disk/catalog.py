from dataclasses import dataclass

from spurlatch.disk.encode import decode, encode
from spurlatch.disk.row import valid_revision
from spurlatch.disk.segment import read_segment
from spurlatch.disk.syncio import atomic_bytes, sync_directory
from spurlatch.errors import DamagedVolume

CATALOG = 'spur.catalog'


@dataclass(frozen=True)
class Catalog:
    durable: int
    runs: tuple

    def publish(self, root):
        data = {'format': 1, 'durable': self.durable, 'runs': [run.reference() for run in self.runs]}
        atomic_bytes(root / CATALOG, encode(data))

    def sweep(self, root):
        named = {run.name for run in self.runs}
        for path in root.glob('tier-*.sst'):
            if path.name not in named:
                path.unlink()
        for path in root.glob('.pending-*'):
            path.unlink()
        sync_directory(root)


def load_catalog(root):
    path = root / CATALOG
    if not path.exists():
        if any(root.glob('tip-*.wal')) or any(root.glob('tier-*.sst')):
            raise DamagedVolume('已有数据但清单缺失')
        catalog = Catalog(0, ())
        catalog.publish(root)
        return catalog
    try:
        data = decode(path.read_bytes())
        if (not isinstance(data, dict) or set(data) != {'format', 'durable', 'runs'}
                or type(data['format']) is not int or data['format'] != 1
                or not isinstance(data['runs'], list)):
            raise DamagedVolume('无效清单格式')
        durable = valid_revision(data['durable'], zero=True)
        runs = tuple(read_segment(root, ref, durable) for ref in data['runs'])
    except (OSError, UnicodeError, ValueError) as exc:
        raise DamagedVolume('不可读取清单') from exc
    if len({run.name for run in runs}) != len(runs) or durable > 0 and not runs:
        raise DamagedVolume('清单段关系无效')
    identities = set()
    for run in runs:
        for row in run.index.ordered():
            identity = (row.key, row.revision)
            if identity in identities:
                raise DamagedVolume('清单包含重复版本')
            identities.add(identity)
    return Catalog(durable, runs)
