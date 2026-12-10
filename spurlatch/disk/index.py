from spurlatch.domain.views import visible


class VersionIndex:
    def __init__(self, rows=()):
        self.versions = {}
        self.count = 0
        self.extend(rows)

    def extend(self, rows):
        for row in rows:
            self.versions.setdefault(row.key, []).append(row)
            self.count += 1

    def get(self, key, revision):
        return visible(self.versions.get(key, ()), revision)

    def ordered(self):
        for key in sorted(self.versions):
            yield from self.versions[key]
