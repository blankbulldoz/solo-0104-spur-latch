from dataclasses import dataclass
from time import perf_counter

from spurlatch.disk.catalog import load_catalog
from spurlatch.disk.state import LayeredState
from spurlatch.disk.wal import load_tip, new_tip, retire, tips
from spurlatch.domain import audit
from spurlatch.errors import DamagedVolume


@dataclass
class Recovery:
    catalog: object
    state: LayeredState
    active: object
    revision: int
    report: dict
    base: object = None


def reopen(root):
    started = perf_counter()
    catalog = load_catalog(root)
    logs = [tip for tip in tips(root) if tip.start > catalog.durable]
    expected = catalog.durable + 1
    replayed = []
    removed = 0
    for index, tip in enumerate(logs):
        rows, expected, removed = load_tip(tip, index == len(logs) - 1, expected)
        replayed.extend(rows)
    if not logs and catalog.durable:
        raise DamagedVolume('缺少清单之后的活动日志段')
    active = logs[-1] if logs else new_tip(root, expected)
    state = LayeredState(catalog.runs, replayed)
    base_row = state.get(audit.BASE_KEY, expected - 1)
    base = base_row.value if base_row is not None else None
    catalog.sweep(root)
    retire(root, active, catalog.durable)
    report = {'replayed': expected - 1 - catalog.durable, 'truncated_bytes': removed,
              'open_ms': round((perf_counter() - started) * 1000, 3)}
    return Recovery(catalog, state, active, expected - 1, report, base)
