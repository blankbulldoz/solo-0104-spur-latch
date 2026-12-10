from bisect import bisect_right
from uuid import uuid4

from spurlatch.errors import RequestError


class Views:
    LIMIT = 64

    def __init__(self):
        self.pins = {}

    def pin(self, revision):
        if len(self.pins) >= self.LIMIT:
            raise RequestError(409, 'view_capacity')
        handle = uuid4().hex
        self.pins[handle] = revision
        return {'view': handle, 'revision': revision}

    def resolve(self, handle, latest):
        if handle is None:
            return latest
        if not isinstance(handle, str) or handle not in self.pins:
            raise RequestError(404, 'unknown_view')
        return self.pins[handle]

    def drop(self, handle):
        self.resolve(handle, None)
        if handle is None:
            raise RequestError(404, 'unknown_view')
        del self.pins[handle]
        return {'released': handle}


def visible(versions, revision):
    index = bisect_right(versions, revision, key=lambda row: row.revision)
    return versions[index - 1] if index else None
