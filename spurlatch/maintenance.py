from spurlatch.disk.catalog import Catalog
from spurlatch.disk.merge import retained_rows
from spurlatch.disk.segment import write_segment
from spurlatch.disk.wal import new_tip, retire


class Maintenance:
    def __init__(self, volume):
        self.volume = volume

    def publish(self, catalog):
        volume = self.volume
        catalog.publish(volume.root)
        volume.catalog = catalog
        volume.state.runs = catalog.runs

    def flush(self):
        volume = self.volume
        try:
            with volume.lock:
                if not volume.state.active.count:
                    return {'durable': volume.catalog.durable, 'versions': 0}
                watermark = volume.revision
                volume.wal = new_tip(volume.root, watermark + 1)
                frozen = volume.state.rotate()
            output = write_segment(volume.root, list(frozen.ordered()))
            with volume.lock:
                self.publish(Catalog(watermark, (*volume.catalog.runs, output)))
                volume.state.frozen = None
                retire(volume.root, volume.wal, watermark)
            return {'durable': watermark, 'versions': output.index.count}
        except Exception:
            with volume.lock:
                volume.blocked = True
            raise

    def compact(self):
        volume = self.volume
        try:
            with volume.lock:
                current = volume.catalog
                if not current.runs:
                    return {'runs': 0, 'versions': 0}
                cutoffs = set(volume.views.pins.values()) | {current.durable}
            output = write_segment(volume.root, list(retained_rows(current.runs, cutoffs)))
            with volume.lock:
                self.publish(Catalog(current.durable, (output,)))
            volume.catalog.sweep(volume.root)
            return {'runs': 1, 'versions': output.index.count}
        except Exception:
            with volume.lock:
                volume.blocked = True
            raise
