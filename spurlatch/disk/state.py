from spurlatch.disk.index import VersionIndex


class LayeredState:
    def __init__(self, runs, replayed):
        self.runs = runs
        self.frozen = None
        self.active = VersionIndex(replayed)

    def indexes(self):
        indexes = [run.index for run in self.runs]
        if self.frozen is not None:
            indexes.append(self.frozen)
        return [*indexes, self.active]

    def get(self, key, revision):
        rows = (index.get(key, revision) for index in self.indexes())
        return max((row for row in rows if row is not None), key=lambda row: row.revision, default=None)

    def scan(self, revision, prefix):
        candidates = {}
        for index in self.indexes():
            for key in index.versions:
                if not key.startswith(prefix):
                    continue
                row = index.get(key, revision)
                prior = candidates.get(key)
                if row is not None and (prior is None or prior.revision < row.revision):
                    candidates[key] = row
        return candidates.values()

    def rotate(self):
        self.frozen, self.active = self.active, VersionIndex()
        return self.frozen
