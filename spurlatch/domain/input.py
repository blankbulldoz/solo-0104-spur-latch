import re

from spurlatch.errors import RequestError

LABEL = re.compile(r'[\w.-]{1,48}', re.UNICODE)
TOKEN = re.compile(r'[0-9a-f]{32}')
MAX_TICK = 2**53 - 1


def label(value):
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise RequestError(422, 'invalid_label')
    return value


def token(value):
    if not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise RequestError(422, 'invalid_ticket')
    return value


def clock(value):
    if type(value) is not int or not 0 <= value <= MAX_TICK:
        raise RequestError(422, 'invalid_clock')
    return value
