from dataclasses import dataclass

from spurlatch.domain.grant import Grant
from spurlatch.domain.input import clock, token
from spurlatch.domain.waitlist import WAIT_PREFIX, Wait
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
            if key == '!clock':
                clock(value)
            elif isinstance(key, str) and key.startswith('t:'):
                identity = token(key[2:])
                if value is not None and Grant.decode(value).ticket != identity:
                    raise DamagedVolume('票据身份与版本键不一致')
            elif isinstance(key, str) and key.startswith(WAIT_PREFIX):
                identity = key[len(WAIT_PREFIX):]
                if value is not None and Wait.decode(value).id != identity:
                    raise DamagedVolume('候补身份与版本键不一致')
            else:
                raise DamagedVolume('无效版本键')
        except RequestError as exc:
            raise DamagedVolume('无效版本数据') from exc
        return cls(key, revision, value)
