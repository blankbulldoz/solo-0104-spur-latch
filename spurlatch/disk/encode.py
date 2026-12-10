import hashlib
import json


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


def decode(raw):
    return json.loads(raw.decode('utf-8'))


def digest(data):
    return hashlib.sha256(data).hexdigest()
