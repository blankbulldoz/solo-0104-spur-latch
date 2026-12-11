from urllib.parse import parse_qs

from spurlatch.domain.input import label
from spurlatch.errors import RequestError
from spurlatch.http import commands

PREFIX = '/latch/v1'
COMMANDS = {
    '/obtain': commands.obtain, '/transfer': commands.transfer, '/renew': commands.renew,
    '/release': commands.release, '/clock': commands.advance, '/permit': commands.permit,
    '/report': commands.report, '/reports': commands.report_batch,
}


def get(volume, path, query):
    if path == '/status':
        return 200, volume.status()
    if path == '/ready':
        state = volume.status()
        return (200 if state['writable'] else 503), {'ready': state['writable'], 'revision': state['revision']}
    if path.startswith('/jobs/'):
        return 200, volume.job(path.removeprefix('/jobs/'))
    if path == '/receipts':
        args = parse_qs(query, keep_blank_values=True, max_num_fields=2)
        if set(args) - {'job', 'arena'} or any(len(values) != 1 for values in args.values()):
            raise RequestError(422, 'invalid_query')
        job = label(args['job'][0]) if 'job' in args else None
        arena = label(args['arena'][0]) if 'arena' in args else None
        return 200, volume.receipts(job, arena)
    if path == '/grants':
        args = parse_qs(query, keep_blank_values=True, max_num_fields=4)
        if set(args) - {'arena', 'view'} or any(len(values) != 1 for values in args.values()):
            raise RequestError(422, 'invalid_query')
        arena = label(args['arena'][0]) if 'arena' in args else None
        view = args['view'][0] if 'view' in args else None
        return 200, volume.inspect(arena, view)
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
