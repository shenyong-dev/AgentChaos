"""Loopback-only static preview, including byte ranges for the local video."""
import argparse
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = (Path(__file__).resolve().parents[1]/'dist-redesign').resolve()

class StaticHandler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.serve(False)

    def do_GET(self):
        self.serve(True)

    def serve(self, body):
        name = unquote(urlsplit(self.path).path).lstrip('/')
        if not name or name.endswith('/'):
            name += 'index.html'
        target = (ROOT/name).resolve()
        if not target.is_relative_to(ROOT) or not target.is_file() or any(p.startswith('.') for p in Path(name).parts):
            self.send_error(404)
            return
        size = target.stat().st_size
        start, end = 0, size-1
        partial = self.headers.get('Range')
        if partial:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', partial)
            if not match or not any(match.groups()):
                self.send_range_error(size)
                return
            left, right = match.groups()
            if left:
                start = int(left)
                end = min(int(right), size-1) if right else size-1
            else:
                start = max(0, size-int(right))
            if start >= size or end < start:
                self.send_range_error(size)
                return
        self.send_response(206 if partial else 200)
        mime = mimetypes.guess_type(str(target))[0] or 'application/octet-stream'
        if target.suffix == '.vtt':
            mime = 'text/vtt; charset=utf-8'
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(end-start+1))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'strict-origin-when-cross-origin')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        if partial:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        if body:
            try:
                with target.open('rb') as stream:
                    stream.seek(start)
                    remaining = end-start+1
                    while remaining:
                        chunk = stream.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def send_range_error(self, size):
        self.send_response(416)
        self.send_header('Content-Range', f'bytes */{size}')
        self.send_header('Content-Length', '0')
        self.end_headers()

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18042)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    ROOT = args.root.resolve()
    if not ROOT.is_dir():
        raise SystemExit('Build the site into a directory before starting the preview.')
    with ThreadingHTTPServer(('127.0.0.1', args.port), StaticHandler) as server:
        print(f'Local: http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
