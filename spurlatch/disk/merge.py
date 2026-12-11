from heapq import merge
from itertools import groupby

from spurlatch.domain import audit
from spurlatch.domain.views import visible


def retained_rows(runs, revisions):
    """Merge runs, keeping versions per view plus every audit row.

    Audit events are the durable history windows replay, so they are kept past
    any view cutoff. Window and baseline rows are immutable singletons and are
    kept whenever some surviving view or the current head can see them.
    """
    merged = merge(*(run.index.ordered() for run in runs), key=lambda row: (row.key, row.revision))
    for key, group in groupby(merged, key=lambda row: row.key):
        versions = list(group)
        if key.startswith(audit.EVENT_PREFIX):
            yield from versions
            continue
        selected = {row.revision: row for cutoff in revisions
                    if (row := visible(versions, cutoff)) is not None}
        if key.startswith(audit.WINDOW_PREFIX) or key == audit.BASE_KEY:
            yield from (selected[revision] for revision in sorted(selected))
            continue
        masking = False
        for revision in sorted(selected):
            row = selected[revision]
            if row.value is None and not masking:
                continue
            yield row
            masking = row.value is not None
