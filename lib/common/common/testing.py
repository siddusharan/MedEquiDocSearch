"""
Shared test doubles for the three tools' test suites (cost/, address/,
images_documents/). `FakeConn` here is the one that was copy-pasted --
same or near-identical -- into 19+ test files across all three packages,
several with docstrings that already point at each other's version (e.g.
test_oem_catalog_crawl.py: "matches address/tests/test_oem_contact_
pipeline_concurrency.py's _FakeConn convention"). Factored out per
CLAUDE.md's >3-files-duplicated rule.

Not a pytest fixture (importing it doesn't require conftest.py wiring) --
just a plain class each test file instantiates directly, the same way the
copy-pasted versions were.
"""


class FakeConn:
    """Stand-in for a psycopg2 connection, covering the two shapes this
    project's tests actually need:

      - No cursor: `FakeConn()` -- for tests where the pipeline under
        test has its own db.py fetch/upsert calls monkeypatched out, and
        only commit()/close()/rollback() bookkeeping matters.
      - With a cursor: `FakeConn(cursor)` -- for tests exercising a real
        db.py function directly against a fake cursor; `conn.cursor(**kw)`
        returns whatever `cursor` object was passed in (see e.g.
        images_documents/tests/test_document_db.py's `_FakeCursor`).

    Always tracks commits/rollbacks/closed, regardless of which shape a
    given test uses -- a superset of what any one copy-pasted version
    tracked, so no test needs to check for an attribute that isn't there.
    """

    def __init__(self, cursor=None):
        self._cursor = cursor
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self, **kwargs):
        if self._cursor is None:
            raise AttributeError(
                "this FakeConn was constructed without a cursor -- "
                "pass one via FakeConn(cursor) if the code under test calls conn.cursor()"
            )
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True
