from heapq import merge
from itertools import groupby

from spurlatch.domain.views import visible


def retained_rows(runs, revisions):
    merged = merge(*(run.index.ordered() for run in runs), key=lambda row: (row.key, row.revision))
    for _, group in groupby(merged, key=lambda row: row.key):
        versions = list(group)
        selected = {row.revision: row for cutoff in revisions
                    if (row := visible(versions, cutoff)) is not None}
        masking = False
        for revision in sorted(selected):
            row = selected[revision]
            if row.value is None and not masking:
                continue
            yield row
            masking = row.value is not None
