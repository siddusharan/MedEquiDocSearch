"""Serve the Doc Search page and its live search API.

Run ``python docsearch/server.py`` (inside the project venv) and open
http://127.0.0.1:8765. Each search runs ``search.py`` in a subprocess with the
same interpreter, which queries every matching vendor profile/API plus web,
archive and FDA sources live.

Environment (all optional):
    HOST                 bind address; default 127.0.0.1 (use 0.0.0.0 in a container)
    PORT                 listen port; default 8765 (``--port`` overrides)
    DOCSEARCH_PASSWORD   when set, every request needs HTTP Basic auth with this
                         password (any username); unset means no login
"""
import argparse
import base64
import hmac
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from matching import exact_phrase, web_search_links

PAGE = Path(__file__).with_name("static") / "index.html"
LIVE_WORKER = Path(__file__).with_name("search.py")
SEARCH_SLOT = BoundedSemaphore(3)  # each search is its own subprocess
CACHE_SECONDS = 600  # repeat clicks within 10 minutes reuse the live result
CACHE_MAX = 500  # oldest entries are dropped beyond this many searches
PASSWORD = os.environ.get("DOCSEARCH_PASSWORD", "")
_cache, _cache_lock = {}, Lock()


class LocalHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server that skips the reverse-DNS lookup on bind."""

    daemon_threads = True

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class DocSearchHandler(BaseHTTPRequestHandler):
    """Routes: ``/`` page, ``/api/search`` (alias ``/api/live-search``), ``/healthz``."""

    def authorized(self):
        """Check HTTP Basic auth against DOCSEARCH_PASSWORD; True when no password is set."""
        if not PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                _, _, supplied = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            except (ValueError, UnicodeDecodeError):
                supplied = ""
            if hmac.compare_digest(supplied.encode(), PASSWORD.encode()):
                return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="MedEquiDocSearch"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def respond(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def respond_json(self, status, data):
        self.respond(status, "application/json; charset=utf-8", json.dumps(data).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/healthz":  # unauthenticated liveness check for hosts
            self.respond_json(200, {"ok": True})
            return
        if not self.authorized():
            return
        if url.path == "/":
            self.respond(200, "text/html; charset=utf-8", PAGE.read_bytes())
            return
        if url.path not in ("/api/search", "/api/live-search"):
            self.respond_json(404, {"error": "Page not found."})
            return
        query = parse_qs(url.query)
        manufacturer = query.get("manufacturer", [""])[0].strip()
        model = query.get("model", [""])[0].strip()
        if not model or max(len(manufacturer), len(model)) > 120:
            self.respond_json(400, {"error": "Enter a model. Both fields allow up to 120 characters."})
            return
        self.live_search(manufacturer, model)

    def live_search(self, manufacturer, model):
        """Run one live search in a subprocess and answer with JSON.

        Response: ``{documents, report, fallback}``; 502 with fallback links when
        the worker fails, 503 when all search slots are busy.
        """
        key = (manufacturer.casefold(), model.casefold())
        with _cache_lock:
            hit = _cache.get(key)
        if hit and monotonic() - hit[0] < CACHE_SECONDS:
            self.respond_json(200, dict(hit[1], cached=True))
            return
        try:
            exact_phrase(model)
        except ValueError as exc:
            self.respond_json(400, {"error": str(exc)})
            return
        if not SEARCH_SLOT.acquire(blocking=False):
            self.respond_json(503, {"error": "Three live searches are already running. Try again shortly."})
            return
        try:
            result = subprocess.run(
                [sys.executable, str(LIVE_WORKER), manufacturer, model],
                check=True, capture_output=True, text=True, timeout=35,
            )
            payload = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.log_error("Live document search failed: %s", exc)
            self.respond_json(502, {"error": "Live search is currently unavailable.", "fallback": web_search_links(manufacturer, model)})
        else:
            body = {"documents": payload.get("documents", []), "report": payload.get("report", []),
                    "fallback": web_search_links(manufacturer, model)}
            with _cache_lock:
                _cache[key] = (monotonic(), body)
                while len(_cache) > CACHE_MAX:
                    _cache.pop(next(iter(_cache)))
            self.respond_json(200, body)
        finally:
            SEARCH_SLOT.release()


def main():
    """Parse ``--host``/``--port`` (defaults from HOST/PORT env) and serve until interrupted."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    args = parser.parse_args()
    for required in (LIVE_WORKER, PAGE):
        if not required.is_file():
            parser.error(f"Required file missing: {required}")
    with LocalHTTPServer((args.host, args.port), DocSearchHandler) as server:
        login = "password required" if PASSWORD else "no login"
        print(f"Doc Search is ready at http://{args.host}:{server.server_port} ({login})", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
