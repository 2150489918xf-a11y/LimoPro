#!/usr/bin/env python3
"""P0 read-only Lichtblick host with one explicit MCAP. No ROS/control endpoints."""

import argparse
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


def byte_range(header, size):
    if not header:
        return 0, size - 1, False
    match = re.fullmatch(r'bytes=(\d*)-(\d*)', header)
    if not match or not any(match.groups()) or size == 0:
        raise ValueError('Only one satisfiable byte range is supported')
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    else:
        if int(last) == 0:
            raise ValueError('Empty suffix range')
        start, end = max(0, size - int(last)), size - 1
    if start >= size or start > end:
        raise ValueError('Unsatisfiable range')
    return start, end, True


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, web_root, data_file=None, layout=None, **kwargs):
        self.web_root = Path(web_root).resolve()
        self.data_file = Path(data_file).resolve() if data_file else None
        self.layout = layout
        super().__init__(*args, **kwargs)

    def do_HEAD(self):
        self.serve(head=True)

    def do_GET(self):
        self.serve(head=False)

    def serve(self, head):
        route = unquote(urlsplit(self.path).path)
        if route in ['/', '/viz']:
            self.send_response(HTTPStatus.TEMPORARY_REDIRECT)
            self.send_header('Location', '/viz/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if route == '/health':
            body = json.dumps({'stage': 'P0', 'read_only': True, 'data_available': bool(self.data_file)}).encode()
            return self.send_bytes(body, 'application/json', head)
        if route == '/data/recording.mcap' and self.data_file:
            path = self.data_file
        elif route.startswith('/viz/'):
            relative = route[len('/viz/'):]
            if '\\' in relative or ':' in relative or '..' in Path(relative).parts:
                return self.send_error(HTTPStatus.NOT_FOUND)
            path = (self.web_root / relative).resolve()
            if path != self.web_root and self.web_root not in path.parents:
                return self.send_error(HTTPStatus.NOT_FOUND)
            if path == self.web_root:
                path = self.web_root / 'index.html'
            if not path.is_file() and not Path(relative).suffix and 'text/html' in self.headers.get('Accept', ''):
                path = self.web_root / 'index.html'
        else:
            return self.send_error(HTTPStatus.NOT_FOUND)
        if not path.is_file():
            return self.send_error(HTTPStatus.NOT_FOUND)
        if path == self.web_root / 'index.html':
            body = path.read_text(encoding='utf-8')
            if self.layout is not None:
                placeholder = '/*LICHTBLICK_SUITE_DEFAULT_LAYOUT_PLACEHOLDER*/'
                if placeholder not in body:
                    return self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, 'Upstream layout placeholder missing')
                encoded = json.dumps(self.layout, ensure_ascii=True).replace('<', '\\u003c')
                body = body.replace(placeholder, encoded)
            return self.send_bytes(body.encode(), 'text/html; charset=utf-8', head)
        size = path.stat().st_size
        try:
            start, end, ranged = byte_range(self.headers.get('Range'), size)
        except ValueError:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header('Content-Range', 'bytes */' + str(size))
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_response(HTTPStatus.PARTIAL_CONTENT if ranged else HTTPStatus.OK)
        self.send_header('Content-Type', {'.mcap': 'application/octet-stream', '.wasm': 'application/wasm',
                                         '.js': 'text/javascript'}.get(path.suffix,
                                          mimetypes.guess_type(str(path))[0] or 'application/octet-stream'))
        self.send_header('Content-Length', str(max(0, end - start + 1)))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Cache-Control', 'no-store' if path == self.data_file else 'public, max-age=3600')
        if ranged:
            self.send_header('Content-Range', 'bytes {}-{}/{}'.format(start, end, size))
        self.end_headers()
        if not head:
            try:
                with path.open('rb') as stream:
                    stream.seek(start)
                    remaining = end - start + 1
                    while remaining > 0:
                        chunk = stream.read(min(256 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Browser cancels outstanding range requests during seek.

    def send_bytes(self, body, content_type, head):
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if not head:
            self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root', required=True, type=Path)
    parser.add_argument('--data-file', type=Path, help='Expose only this file at /data/recording.mcap')
    parser.add_argument('--layout', type=Path, help='Upstream default layout JSON, served in memory')
    parser.add_argument('--host', default='127.0.0.1', help='Use 0.0.0.0 explicitly for trusted LAN testing')
    parser.add_argument('--port', type=int, default=8088)
    args = parser.parse_args()
    if not (args.web_root / 'index.html').is_file():
        parser.error('Web root must contain the verified upstream index.html')
    if args.data_file and (not args.data_file.is_file() or args.data_file.suffix != '.mcap'):
        parser.error('Data file must be an existing MCAP')
    layout = json.loads(args.layout.read_text(encoding='utf-8')) if args.layout else None
    handler = partial(Handler, web_root=args.web_root, data_file=args.data_file, layout=layout)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(json.dumps({'url': 'http://{}:{}/viz/'.format(args.host, args.port),
                      'mcap': '/data/recording.mcap' if args.data_file else None,
                      'read_only': True}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
