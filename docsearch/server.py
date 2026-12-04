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
from pdf_extract import ExtractionError, MAX_BYTES, extract
from remote_pdf import download_pdf, is_pdf_link

PAGE = Path(__file__).with_name("static") / "index.html"
LIVE_WORKER = Path(__file__).with_name("search.py")
SEARCH_SLOT = BoundedSemaphore(3)  # each search is its own subprocess
EXTRACTION_SLOT = BoundedSemaphore(1)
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
    """Serve the search page, live document search and PDF attribute extraction."""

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

    def do_POST(self):
        # End the connection on rejected uploads without reading an untrusted body.
        self.close_connection = True
        if not self.authorized():
            return
        url = urlsplit(self.path)
        if url.path == "/api/extract-result":
            self.extract_result()
            return
        if url.path != "/api/extract":
            self.respond_json(404, {"error": "Page not found."})
            return
        if self.headers.get_content_type() != "application/pdf":
            self.respond_json(415, {"error": "Choose a PDF file."})
            return
        query = parse_qs(url.query)
        model = query.get("model", [""])[0].strip()
        filename = query.get("file", [""])[0]
        if not model or len(model) > 120:
            self.respond_json(400, {"error": "Enter the equipment model named in the PDF."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_BYTES:
            self.respond_json(413, {"error": "Choose a PDF under 25 MB."})
            return
        if not EXTRACTION_SLOT.acquire(blocking=False):
            self.respond_json(503, {"error": "An extraction is running. Try again shortly."})
            return
        try:
            self.connection.settimeout(30)
            payload = self.rfile.read(length)
            if len(payload) != length:
                raise ExtractionError("The PDF upload was interrupted.")
            result = extract(payload, model, filename)
        except TimeoutError:
            self.respond_json(408, {"error": "The PDF upload timed out."})
        except ExtractionError as exc:
            self.respond_json(422, {"error": str(exc)})
        else:
            self.respond_json(200, result)
        finally:
            EXTRACTION_SLOT.release()

    def extract_result(self):
        if self.headers.get_content_type() != "application/json":
            self.respond_json(415, {"error": "Choose a PDF from the search results."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError
            self.connection.settimeout(15)
            request = json.loads(self.rfile.read(length))
            model, manufacturer, link = (request.get(key, "") for key in ("model", "manufacturer", "url"))
            if not all(isinstance(value, str) for value in (model, manufacturer, link)):
                raise ValueError
            model, manufacturer = model.strip(), manufacturer.strip()
            if not model or max(len(model), len(manufacturer)) > 120:
                raise ValueError
        except TimeoutError:
            self.respond_json(408, {"error": "The request timed out. Try again."})
            return
        except (ValueError, AttributeError):
            self.respond_json(400, {"error": "Choose a PDF from the search results."})
            return
        with _cache_lock:
            hit = _cache.get((manufacturer.casefold(), model.casefold()))
        if not (hit and monotonic() - hit[0] < CACHE_SECONDS and is_pdf_link(link)
                and any(row["url"] == link for row in hit[1]["documents"])):
            self.respond_json(404, {"error": "Search again to refresh this PDF result."})
            return
        if not EXTRACTION_SLOT.acquire(blocking=False):
            self.respond_json(503, {"error": "An extraction is running. Try again shortly."})
            return
        try:
            filename, payload = download_pdf(link)
            result = extract(payload, model, filename)
        except ExtractionError as exc:
            self.respond_json(422, {"error": str(exc)})
        else:
            self.respond_json(200, result)
        finally:
            EXTRACTION_SLOT.release()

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
            docs = [dict(doc, can_extract=is_pdf_link(doc["url"])) for doc in payload.get("documents", [])]
            body = {"documents": docs, "report": payload.get("report", []),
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
