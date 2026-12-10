import json

from spurlatch.errors import RequestError


def reject_constant(value):
    raise ValueError(value)


def read_json(headers, stream):
    if headers.get('Transfer-Encoding') or headers.get_content_type() != 'application/json':
        raise RequestError(415, 'expected_json')
    try:
        length = int(headers['Content-Length'])
    except (ValueError, TypeError) as exc:
        raise RequestError(411, 'expected_length') from exc
    if not 0 < length <= 65536:
        raise RequestError(413, 'invalid_body_size')
    try:
        payload = stream.read(length)
        if len(payload) != length:
            raise ValueError('short body')
        data = json.loads(payload.decode('utf-8'), parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise RequestError(400, 'malformed_json') from exc
    if not isinstance(data, dict):
        raise RequestError(422, 'expected_object')
    return data
