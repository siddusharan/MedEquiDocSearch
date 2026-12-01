"""
Thread-safe "block until at least `min_interval` seconds since the last
request" pattern, extracted from the identical lock+sleep block that used
to be duplicated in discovery/web.py (Startpage, 2.5s) and
discovery/openfda.py (openFDA, 0.3s) before the cost/address/
images_documents split. Each caller constructs its own instance with its
own interval; instances are process-global (module-level), matching the
original single-process, no-multiprocessing constraint both throttled
call sites already depended on.
"""
import threading
import time


class Throttle:
    def __init__(self, min_interval):
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last_request = 0.0

    def wait(self):
        with self._lock:
            wait = self.min_interval - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.time()
