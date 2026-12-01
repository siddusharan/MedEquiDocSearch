"""
Generic Stage 2 (download / language-gate / classify / scan / upload /
record) engine for OemApiProfile-driven vendor document pipelines.
Replaces the duplicated bodies of scripts/baxter_download_scan_upload.py
and scripts/download_scan_upload_siemens.py -- ClamAV scanning, the
catalog.device_asset_files upsert SQL, and the overall stage/download/
scan/upload/record sequence were byte-identical copy-paste across both
and now live here once. Only how to build a match's download URL/bytes,
classify it, and shape its S3 key (`profile.build_source_url` /
`profile.download` / `profile.classify` / `profile.s3_key_for`) differ,
and those stay in each profile module.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import requests

from common import config as common_config
from images_documents import db
from images_documents.language_filter import should_move_forward_document

DOWNLOAD_TIMEOUT = 30
CLAMSCAN_TIMEOUT = 60


def scan_file(path):
    """
    Returns ('clean'|'infected'|'error', detail). Never raises.

    Resolves the clamscan binary via common.config.CLAMSCAN_PATH (an
    explicit env override) first, falling back to `shutil.which` (works
    as long as clamscan is on PATH, e.g. `brew install clamav`) --
    resolved fresh on every call (not cached at import time) so tests can
    monkeypatch either knob. Raises a clear, actionable error if neither
    resolves anything, rather than silently skipping a scan required by
    PRODUCTION_PLAN.md section 6.2.
    """
    clamscan_path = common_config.CLAMSCAN_PATH or shutil.which("clamscan")
    if not clamscan_path:
        raise RuntimeError(
            "clamscan not found. Install ClamAV (e.g. `brew install clamav` "
            "on macOS) so it's on PATH, or set CLAMSCAN_PATH in your .env."
        )
    try:
        result = subprocess.run([clamscan_path, "--no-summary", str(path)],
                                 capture_output=True, text=True, timeout=CLAMSCAN_TIMEOUT)
    except Exception as exc:
        return "error", str(exc)
    if result.returncode == 0:
        return "clean", None
    if result.returncode == 1:
        return "infected", result.stdout.strip()
    return "error", (result.stderr or result.stdout).strip()


def download_pdf(url, session=None, headers=None, timeout=DOWNLOAD_TIMEOUT):
    """
    GETs `url` and returns the response bytes only if the request
    succeeded (200) AND the content really starts with the PDF magic
    bytes (`%PDF-`) -- defensive against a broken link, redirect, or
    third-party mirror serving an HTML viewer instead of a raw file.
    Returns None on any failure. Never raises.
    """
    getter = session or requests
    try:
        resp = getter.get(url, headers=headers, timeout=timeout)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    if not resp.content.startswith(b"%PDF-"):
        return None
    return resp.content


def record_file(conn, staging_id, device_id, s3_bucket, s3_key, original_url, content_length,
                 scan_status, scan_detail):
    """
    Always writes one row, even when `s3_key` is None (infected/error) --
    an auditable record of every download attempt, clean or not.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO catalog.device_asset_files
                (staging_id, device_id, s3_bucket, s3_key, original_url, content_length,
                 scan_status, scan_detail, downloaded_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (staging_id) DO UPDATE SET
                device_id = EXCLUDED.device_id,
                s3_bucket = EXCLUDED.s3_bucket,
                s3_key = EXCLUDED.s3_key,
                original_url = EXCLUDED.original_url,
                content_length = EXCLUDED.content_length,
                scan_status = EXCLUDED.scan_status,
                scan_detail = EXCLUDED.scan_detail,
                downloaded_at = now()
            """,
            (staging_id, device_id, s3_bucket, s3_key, original_url, content_length,
             scan_status, scan_detail),
        )
    conn.commit()


def process_match(profile, conn, s3, m, dry_run=False, s3_prefix=None):
    """
    Runs the full stage/download/scan/upload/record pipeline for one
    confirmed match. Returns a dict of which stats buckets to increment
    (caller aggregates) -- same shape every vendor's `process_match()`
    already returned, so a future incremental/parallel runner (mirroring
    scripts/siemens_incremental_pipeline.py) can reuse this unmodified.

    `s3_prefix` defaults to `profile.default_s3_prefix` but can be
    overridden per-call.
    """
    device_id = m["device_id"]
    oem_id = m["oem_id"]
    document_id = m["document_id"]
    title = m["title"]

    stats = {}

    # Tier 3: this vendor's real file is behind a bot-wall (e.g. GE
    # Healthcare's CAPTCHA-shaped download endpoint) -- never download,
    # never scan, never upload. Stage a stable, human-clickable reference
    # link instead (profile.build_reference_url, not build_source_url --
    # the two can differ, e.g. GE's real doc URL is a short-lived signed
    # CloudFront link that wouldn't even still work later).
    if profile.reference_only:
        reference_url = profile.build_reference_url(m)
        asset_type = profile.classify(m)
        db.upsert_device_asset(
            conn, device_id, oem_id, asset_type, reference_url, title,
            m.get("found_on_url"), None, None,
            profile.classification_method, m.get("confidence", "high"),
            [f"search_term={m['search_term']!r} matched {m['match_field']}={m['matched_value']!r} "
             f"(reference-only: source is bot-gated, never downloaded)"],
        )
        conn.commit()
        stats["staged"] = 1
        stats["reference_only"] = 1
        print(f"device={device_id} doc={document_id} -> REFERENCE ONLY: {reference_url}")
        return stats

    source_url = profile.build_source_url(m)

    content = profile.download(m, None)
    if content is None:
        print(f"device={device_id} doc={document_id} -> download FAILED or not a real PDF")
        stats["download_failed"] = 1
        return stats
    stats["downloaded"] = 1

    # Language gate runs against the downloaded PDF's real text (falling
    # back to title+description only if the PDF has no usable text
    # layer). Must happen after download (needs the bytes) and before
    # staging so a blocked document never gets a device_asset_staging row.
    if not should_move_forward_document(content, title=title, description=m.get("description")):
        print(f"device={device_id} doc={document_id} -> SKIPPED (not English): {title!r}")
        stats["skipped_non_english"] = 1
        return stats

    asset_type = profile.classify(m)

    staging_id = db.upsert_device_asset(
        conn, device_id, oem_id, asset_type, source_url, title,
        m.get("found_on_url"), "application/pdf", None,
        profile.classification_method, m.get("confidence", "high"),
        [f"search_term={m['search_term']!r} matched {m['match_field']}={m['matched_value']!r}"],
    )
    conn.commit()
    stats["staged"] = 1

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    scan_status, scan_detail = scan_file(tmp_path)
    print(f"device={device_id} doc={document_id} -> {len(content)} bytes, scan={scan_status}")

    s3_key = None
    if scan_status == "clean":
        stats["clean"] = 1
        prefix = s3_prefix or profile.default_s3_prefix
        s3_key = f"{prefix}/{profile.s3_key_for(m)}"
        if not dry_run:
            s3.put_object(Bucket=common_config.S3_BUCKET, Key=s3_key, Body=content,
                           ContentType="application/pdf")
            stats["uploaded"] = 1
    elif scan_status == "infected":
        stats["infected"] = 1
        print(f"  INFECTED: {scan_detail}")

    Path(tmp_path).unlink(missing_ok=True)

    if not dry_run:
        record_file(conn, staging_id, device_id, common_config.S3_BUCKET, s3_key, source_url,
                    len(content), scan_status, scan_detail)

    return stats


def run_pipeline(profile, matches_path=None, dry_run=False, s3_prefix=None):
    """
    Loads confirmed matches from `matches_path` (default:
    `profile.out_path`), processes each via `process_match`, and prints
    an aggregate summary -- the shared body behind
    scripts/download_scan_upload_oem_matches.py's `main()`.
    """
    import json

    import boto3

    from common.db import get_connection

    path = matches_path or profile.out_path
    with open(path) as f:
        matches = json.load(f)
    print(f"{len(matches)} confirmed matches to process{' (DRY RUN)' if dry_run else ''}\n")

    conn = get_connection()
    s3 = boto3.client("s3") if not dry_run else None

    stats = {"staged": 0, "downloaded": 0, "clean": 0, "infected": 0,
              "download_failed": 0, "uploaded": 0, "skipped_non_english": 0}

    for m in matches:
        delta = process_match(profile, conn, s3, m, dry_run=dry_run, s3_prefix=s3_prefix)
        for k, v in delta.items():
            stats[k] += v

    print("\n" + "=" * 64)
    print(f"{profile.name.upper()} DOWNLOAD/SCAN/UPLOAD COMPLETE")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    print("=" * 64)
    conn.close()
    return stats
