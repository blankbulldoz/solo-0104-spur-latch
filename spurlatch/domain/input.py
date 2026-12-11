import re

from spurlatch.errors import RequestError

LABEL = re.compile(r'[\w.-]{1,48}', re.UNICODE)
TOKEN = re.compile(r'[0-9a-f]{32}')
MAX_TICK = 2**53 - 1

# /permit mode discriminators. The canonical value is "prefix"; the aliases
# keep callers written against the earlier naming experiments working.
PREFIX_MODES = {'prefix', 'partial', 'max_prefix', 'max_writable_prefix',
                'writable_prefix', 'prefix_write', 'best_effort'}
FULL_MODES = {'full', 'strict', 'whole', 'all', 'exact'}
PREFIX_FLAG_FIELDS = ('prefix', 'partial', 'max_prefix', 'want_prefix',
                      'prefix_mode', 'request_prefix', 'allow_partial', 'partial_prefix')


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


def revision(value):
    if type(value) is not int or value < 1:
        raise RequestError(422, 'invalid_revision')
    return value


def permit_mode(data):
    """Resolve the optional whole-span/prefix selector on a /permit request.

    Absent selector means whole-span verification (the historical contract).
    Accepts ``mode`` strings and boolean shorthand fields.
    """
    if 'mode' in data:
        return mode(data['mode']) == 'prefix'
    for name in PREFIX_FLAG_FIELDS:
        if name in data:
            flag = data[name]
            if not isinstance(flag, bool):
                raise RequestError(422, 'invalid_fields', fields=[*PREFIX_FLAG_FIELDS, 'mode'])
            return flag
    return False


def mode(value):
    if not isinstance(value, str):
        raise RequestError(422, 'invalid_mode')
    normalized = value.strip().lower().replace('-', '_')
    if normalized in PREFIX_MODES:
        return 'prefix'
    if normalized in FULL_MODES:
        return 'full'
    raise RequestError(422, 'invalid_mode', modes=['full', 'prefix'])
