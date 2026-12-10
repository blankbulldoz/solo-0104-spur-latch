from spurlatch.disk.encode import decode, encode
from spurlatch.disk.row import Row, valid_revision
from spurlatch.errors import DamagedVolume


def make_rows(revision, changes):
    return [Row(key, revision, value) for key, value in sorted(changes.items())]


def serialize(revision, rows):
    return encode([revision, [row.encode() for row in rows]])


def deserialize(payload):
    try:
        revision, entries = decode(payload)
        valid_revision(revision)
        if not isinstance(entries, list) or not entries:
            raise ValueError('empty transaction')
        rows = [Row.decode(entry) for entry in entries]
    except (ValueError, TypeError, UnicodeError) as exc:
        raise DamagedVolume('无效事务帧') from exc
    if len({row.key for row in rows}) != len(rows) or any(row.revision != revision for row in rows):
        raise DamagedVolume('事务行与序号不一致')
    return revision, rows
