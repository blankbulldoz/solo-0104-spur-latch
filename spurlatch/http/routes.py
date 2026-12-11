from urllib.parse import parse_qs

from spurlatch.domain.input import label, wait_token
from spurlatch.errors import RequestError
from spurlatch.http import commands

PREFIX = '/latch/v1'
COMMANDS = {
    '/obtain': commands.obtain, '/transfer': commands.transfer, '/renew': commands.renew,
    '/release': commands.release, '/clock': commands.advance, '/permit': commands.permit,
    '/wait': commands.wait_enqueue, '/wait/cancel': commands.wait_cancel,
    # /queue 是候补队列的同义入口，便于按“队列”习惯调用。
    '/queue': commands.wait_enqueue, '/queue/cancel': commands.wait_cancel,
    '/waitlist': commands.wait_enqueue,
}


def _single_query(args, allowed):
    if set(args) - set(allowed) or any(len(values) != 1 for values in args.values()):
        raise RequestError(422, 'invalid_query')
    return args


def _waitlist(volume, query):
    args = parse_qs(query, keep_blank_values=True, max_num_fields=4)
    _single_query(args, {'arena'})
    arena = label(args['arena'][0]) if 'arena' in args else None
    return 200, volume.waitlist(arena)


def _wait_one(volume, raw_id):
    return 200, volume.wait_get(wait_token(raw_id))


def get(volume, path, query):
    if path == '/status':
        return 200, volume.status()
    if path == '/ready':
        state = volume.status()
        return (200 if state['writable'] else 503), {'ready': state['writable'], 'revision': state['revision']}
    if path.startswith('/jobs/'):
        return 200, volume.job(path.removeprefix('/jobs/'))
    if path == '/grants':
        args = parse_qs(query, keep_blank_values=True, max_num_fields=4)
        _single_query(args, {'arena', 'view'})
        arena = label(args['arena'][0]) if 'arena' in args else None
        view = args['view'][0] if 'view' in args else None
        return 200, volume.inspect(arena, view)
    if path in {'/waitlist', '/queue'}:
        return _waitlist(volume, query)
    if path.startswith('/wait/'):
        return _wait_one(volume, path.removeprefix('/wait/'))
    if path.startswith('/queue/'):
        return _wait_one(volume, path.removeprefix('/queue/'))
    raise RequestError(404, 'unknown_route')


def post(volume, path, data):
    if path in COMMANDS:
        return 200, COMMANDS[path](volume, data)
    if path == '/unpin':
        view, = commands.fields(data, 'view')
        return 200, volume.unpin(view)
    if path in {'/pin', '/flush', '/compact'}:
        commands.fields(data)
        if path == '/pin':
            return 201, volume.pin()
        return 202, volume.start(path[1:])
    raise RequestError(404, 'unknown_route')
