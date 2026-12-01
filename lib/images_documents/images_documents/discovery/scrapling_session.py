"""
A requests.Session-shaped adapter over a stealth-browser fetch, for the
subset of document-crawl calls that need to get past a Cloudflare/Akamai/
PerimeterX/DataDome bot-gate (TIER 3 in oem_tier_scout.py's classification)
that a plain requests.Session() can never pass -- see
../../oem_domain/document_fetch_worker.py's module docstring for the full
rationale and its limits (Cloudflare only, not Akamai/PerimeterX/DataDome).

Every discovery function this project has (document_crawl.py,
oem_catalog_crawl.py, resource_hub_documents.py, product_page_documents.py)
takes a `session` parameter and calls exactly `session.get(url, headers=...,
timeout=..., allow_redirects=...)`, then reads `.status_code`, `.content`,
`.text`, `.headers`, `.url` off the result -- this module's whole job is to
expose that same surface backed by document_fetch_worker.py's subprocess
instead of a socket, so **no discovery function needed to change** to gain
TIER 3 coverage. The caller decides which session to hand a given OEM group
(see scripts/run_full_segment_harvest.py) -- this class is deliberately not
wired in as anyone's default.

Same "OS-process-based hard timeout" reasoning as find_websites.py's
Worker class: a stuck Playwright call inside the subprocess does not
reliably respond to in-process cancellation, so a stuck request is handled
by SIGKILL-ing and respawning the subprocess, never by trying to interrupt
it cooperatively.
"""
import json
import queue
import subprocess
import sys
import threading
from base64 import b64decode
from pathlib import Path

# This file lives at images_documents/images_documents/discovery/ -- three
# `.parent`s up from here is images_documents/ (the outer project dir,
# sibling of oem_domain/ and oem_domain_finder/), not the repo root.
_PROJECT_DIR = Path(__file__).resolve().parent.parent.parent
WORKER_PATH = str(_PROJECT_DIR / "oem_domain" / "document_fetch_worker.py")
# document_fetch_worker.py imports `scrapling`, which lives in
# oem_domain_finder's venv (not images_documents' own venv) -- same
# cross-project-venv-subprocess pattern already used to call the
# oem_domain/ Scrapling workers from resolve_parent_websites.py.
WORKER_PYTHON = str(_PROJECT_DIR.parent / "oem_domain_finder" / "venv" / "bin" / "python3")

DEFAULT_HARD_TIMEOUT = 25  # seconds -- wall-clock budget per request, enforced by SIGKILL
RESTART_EVERY = 100  # restart the subprocess every N requests even absent a timeout,
# same staleness-avoidance the existing Worker classes in this codebase use


class _ScraplingResponse:
    """Minimal requests.Response look-alike -- only the attributes this
    codebase's discovery functions actually read (see module docstring)."""

    def __init__(self, status, content, headers, url):
        self.status_code = status
        self.content = content
        self.headers = headers or {}
        self.url = url

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")


class ScraplingCrawlSession:
    """
    Drop-in replacement for requests.Session, usable anywhere this
    codebase's discovery functions accept a `session` -- but backed by a
    real stealth Chromium instance via document_fetch_worker.py, for OEMs
    a plain requests.Session() can't reach at all (TIER 3).

    One instance keeps ONE subprocess (one Chromium) alive across many
    `.get()` calls -- construct one per run (or per worker thread in a
    concurrent harvester), not one per request; spinning up a fresh
    headless Chromium per call would erase the whole point of the
    long-lived-worker pattern (see website_worker.py's own docstring).

    Only `.get()` is implemented -- every discovery function in this
    codebase only ever calls `.get()`, never `.post()`/`.head()`/etc.
    """

    def __init__(self, hard_timeout=DEFAULT_HARD_TIMEOUT, restart_every=RESTART_EVERY):
        self.hard_timeout = hard_timeout
        self.restart_every = restart_every
        self._requests_since_restart = 0
        self.proc = None
        self._out_q = None
        self._reader_thread = None
        self._spawn()

    def _spawn(self):
        self.proc = subprocess.Popen(
            [WORKER_PYTHON, WORKER_PATH],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self._out_q = queue.Queue()

        def _reader():
            try:
                for line in self.proc.stdout:
                    self._out_q.put(line)
            except Exception:
                pass

        self._reader_thread = threading.Thread(target=_reader, daemon=True)
        self._reader_thread.start()
        self._requests_since_restart = 0

    def _kill(self):
        try:
            self.proc.kill()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass

    def _restart(self):
        self._kill()
        self._spawn()

    def close(self):
        self._kill()

    def get(self, url, headers=None, timeout=None, allow_redirects=True, **_ignored):
        """
        Fetch `url` through the stealth-browser subprocess. `headers` and
        `allow_redirects` are accepted for call-signature compatibility
        with every discovery function's `session.get(...)` call (a real
        browser always follows redirects and sends its own realistic
        header set, so these are intentionally no-ops here -- overriding a
        stealth browser's own fingerprinted headers with plain-requests
        headers would undermine the entire point of routing through it).
        `timeout` (seconds) becomes the worker's own per-fetch budget, but
        never exceeds `self.hard_timeout` -- the wall-clock kill budget for
        the whole round trip including subprocess IPC overhead.

        On any failure (timeout, dead subprocess, bad reply, or a fetch
        error reported by the worker itself), returns a synthetic 599
        response with empty content rather than raising -- every discovery
        function here already treats a non-200 status as "nothing found",
        so this composes with their existing never-raise convention
        without each of them needing a try/except for this session type
        specifically.
        """
        fetch_timeout = min(timeout or self.hard_timeout, self.hard_timeout)
        payload = json.dumps({"url": url, "timeout": fetch_timeout})
        try:
            self.proc.stdin.write(payload + "\n")
            self.proc.stdin.flush()
        except Exception:
            self._restart()
            return _ScraplingResponse(599, b"", {}, url)

        try:
            line = self._out_q.get(timeout=self.hard_timeout)
        except queue.Empty:
            self._restart()
            return _ScraplingResponse(599, b"", {}, url)

        try:
            result = json.loads(line)
        except Exception:
            self._restart()
            return _ScraplingResponse(599, b"", {}, url)

        self._requests_since_restart += 1
        if self._requests_since_restart >= self.restart_every:
            self._restart()

        if "error" in result:
            return _ScraplingResponse(599, b"", {}, url)

        content = b64decode(result["content_b64"])
        return _ScraplingResponse(
            result["status"], content, result.get("headers") or {},
            result.get("final_url") or url,
        )
