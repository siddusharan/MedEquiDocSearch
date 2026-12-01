"""
Central configuration shared by every enrichment tool (cost/, address/,
images_documents/).

Everything secret or environment-specific (DB credentials) is read from
environment variables -- optionally loaded from a local `.env` file, which
is gitignored and never committed -- instead of being hardcoded in source.
See PRODUCTION_PLAN.md section 6.1 ("Secrets & access control").

MedEquiDocSearch copy: DB_PASSWORD defaults to empty because the search never
opens a database; the bundled pipeline modules that do will fail to connect.

Domain-specific constants (PLACEHOLDER_COST, TIER_B_TRIGGER, ...) live in
each tool's own config.py, not here -- only what's genuinely shared across
all three tools belongs in this module.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_ENV_FILE)  # no-op if the file doesn't exist


def _required(name):
    val = os.environ.get(name)
    if not val:
        raise RuntimeError(
            f"Missing required environment variable: {name}. "
            f"Copy common/.env.example to common/.env and fill it in."
        )
    return val


DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "5432")
DB_NAME = os.environ.get("DB_NAME", "massrx")
DB_USER = os.environ.get("DB_USER", "postgres")
# MedEquiDocSearch never opens a database, so a missing password is allowed here;
# database code paths in the bundled pipeline libraries will fail if they are used.
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")

# Optional -- raises the openFDA rate limit from 40 req/min (keyless) to
# 240 req/min. Free signup: https://open.fda.gov/apis/authentication/.
# Empty string (not required) so the FDA tier still works, just slower,
# in environments where no key has been provisioned yet.
OPENFDA_API_KEY = os.environ.get("OPENFDA_API_KEY", "")

# S3 bucket the images_documents document pipelines (Baxter/Siemens/etc.)
# upload scanned assets to. Previously hardcoded identically in 3+
# separate scripts; centralized here so it's set once.
S3_BUCKET = os.environ.get("S3_BUCKET", "massrx-device-documents")

# Optional. Absolute path to the clamscan binary used to virus-scan any
# downloaded file before it's opened by a parser or uploaded to S3, per
# PRODUCTION_PLAN.md section 6.2. Leave unset/empty to auto-resolve via
# `shutil.which("clamscan")` at call time (works as long as clamscan is
# on PATH, e.g. `brew install clamav` on macOS). Set explicitly only if
# clamscan isn't discoverable via PATH in your environment.
CLAMSCAN_PATH = os.environ.get("CLAMSCAN_PATH", "")

DB_DSN = f"host={DB_HOST} port={DB_PORT} dbname={DB_NAME} user={DB_USER} password={DB_PASSWORD}"

SHARED_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
