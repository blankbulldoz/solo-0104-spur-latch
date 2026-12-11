from dataclasses import dataclass

from spurlatch.domain import audit
from spurlatch.domain.grant import Grant
from spurlatch.domain.input import clock, token
from spurlatch.errors import DamagedVolume, RequestError


def valid_revision(revision, *, zero=False):
    if type(revision) is not int or revision < (0 if zero else 1):
        raise DamagedVolume('无效提交序号')
    return revision


@dataclass(frozen=True)
class Row:
    key: str
    revision: int
    value: object

    def encode(self):
        return [self.key, self.revision, self.value]

    @classmethod
    def decode(cls, data):
        if not isinstance(data, list) or len(data) != 3:
            raise DamagedVolume('无效版本行')
        key, revision, value = data
        valid_revision(revision)
        try:
            check(key, value, revision)
        except RequestError as exc:
            raise DamagedVolume('无效版本数据') from exc
        return cls(key, revision, value)


def check(key, value, revision):
    """Validate a version row by key family."""
    if key == '!clock':
        clock(value)
    elif key == audit.BASE_KEY:
        audit.check_base(value)
    elif isinstance(key, str) and key.startswith(audit.WINDOW_PREFIX):
        audit.check_window(key, value)
    elif isinstance(key, str) and key.startswith(audit.EVENT_PREFIX):
        event_revision, _ = audit.check_event(key, value)
        if event_revision != revision:
            raise DamagedVolume('复盘事件序号与行不一致')
    elif isinstance(key, str) and key.startswith('t:'):
        identity = token(key[2:])
        if value is not None and Grant.decode(value).ticket != identity:
            raise DamagedVolume('票据身份与版本键不一致')
    else:
        raise DamagedVolume('无效版本键')
