from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlsplit

from spurlatch.disk.encode import encode
from spurlatch.errors import RequestError
from spurlatch.http import assets, routes
from spurlatch.http.body import read_json


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def reply(self, status, mime, payload):
        self.send_response(status)
        self.send_header('Content-Type', f'{mime}; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Instance-Id', getattr(self.server, 'instance_id', 'unidentified'))
        self.end_headers()
        self.wfile.write(payload)

    def serve(self, mutate):
        try:
            url = urlsplit(self.path)
            if url.path.startswith(routes.PREFIX + '/'):
                path = url.path[len(routes.PREFIX):]
                if mutate and url.query:
                    raise RequestError(422, 'invalid_query')
                if mutate:
                    response = routes.post(self.server.volume, path, read_json(self.headers, self.rfile))
                else:
                    response = routes.get(self.server.volume, path, url.query)
            else:
                entry = assets.asset(url.path) if not mutate else None
                if entry is None:
                    raise RequestError(404, 'unknown_route')
                self.reply(200, *entry)
                return
        except RequestError as exc:
            response = exc.status, {'error': exc.code, **exc.details}
        except ValueError:
            response = 400, {'error': 'invalid_query'}
        status, body = response
        self.reply(status, 'application/json', encode(body))

    def do_GET(self):
        self.serve(False)

    def do_POST(self):
        self.serve(True)


class Server(ThreadingMixIn, HTTPServer):
    request_queue_size = 64

    def __init__(self, address, volume):
        self.volume = volume
        super().__init__(address, Handler)
