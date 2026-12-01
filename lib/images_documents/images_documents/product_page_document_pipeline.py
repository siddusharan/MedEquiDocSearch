"""
OEM-level orchestrator for Phase 2b document discovery: per OEM, scan
every not-yet-scanned cached product page (discovery/
product_page_documents.py) for outbound document links, then match every
cached document against every device under that OEM (discovery/
document_match.py, reused unmodified from Phase 2) and write results to
catalog.device_asset_staging (device-level) or catalog.oem_document_staging
(OEM-level). Same ThreadPoolExecutor + Lock shape as
document_backfill_pipeline.run/oem_catalog_backfill_pipeline.run.

Resumability is per-page, not per-OEM: oem_catalog_cache.doc_links is NULL
until a page has been scanned (see db.mark_page_doc_links_scanned). This is
a different resumability signal than Phase 2's own source_type='document'
NOT EXISTS check (db.fetch_oems_with_resolved_domain) -- reusing that
check here would incorrectly treat "Phase 2's sitemap crawl already ran
for this OEM" as "Phase 2b's page scan already ran for this OEM," two
unrelated facts that happen to write into the same table (see
docs/superpowers/specs/2026-07-30-phase2b-product-page-document-links-design.md).

Unlike Phase 2's own document_backfill_pipeline.py (which needed a
follow-up fix for this after its first at-scale run), the per-OEM
try/except is here from the start -- one OEM's unexpected exception is
caught, counted, and logged, never allowed to kill the rest of the batch.
"""
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

import requests

from common.db import get_connection

from . import db
from .discovery.document_match import match_devices_against_documents
from .discovery.product_page_documents import scan_oem_pages_for_documents
from .discovery.resource_hub_documents import scan_oem_hub_pages_for_documents


def process_oem_pages(conn, oem_id, dry_run, stats, seq, session=None, reprocess_all=False):
    """
    Scan this OEM's not-yet-scanned cached pages for document links, then
    match+stage every cached document against every device under it.
    Returns True if at least one document was cached (or would have been,
    under dry_run).
    """
    pages = db.fetch_unscanned_pages_for_oem(conn, oem_id, reprocess_all=reprocess_all)
    if not pages:
        stats["zero_pages"] += 1
        return False

    cached = scan_oem_pages_for_documents(conn, oem_id, pages, session=session, dry_run=dry_run)
    cached += scan_oem_hub_pages_for_documents(conn, oem_id, pages, session=session, dry_run=dry_run)
    if not dry_run:
        conn.commit()
    stats["pages_scanned"] += len(pages)

    if cached == 0:
        stats["zero_documents"] += 1
        print(f"[{seq}] oem={oem_id} pages={len(pages)} -> 0 documents")
        return False

    stats["oems_with_documents"] += 1
    stats["documents_cached"] += cached

    if dry_run:
        print(f"[{seq}] oem={oem_id} pages={len(pages)} cached={cached} documents (dry-run, no staging)")
        return True

    devices = db.fetch_devices_for_oem(conn, oem_id)
    documents = db.fetch_cached_documents_for_oem(conn, oem_id)
    device_matches, oem_matches = match_devices_against_documents(devices, documents)

    for document, device in device_matches:
        db.upsert_device_asset(
            conn, device["device_id"], oem_id, document["document_category"],
            document["url"], document["title"], None, None, None,
            "identifier_token_match", "high", [f"identifier match on document {document['url']}"],
        )
        stats["device_staged"] += 1

    for document in oem_matches:
        db.upsert_oem_document_staging(
            conn, oem_id, document["document_category"], document["url"], document["title"], None,
        )
        stats["oem_staged"] += 1

    conn.commit()
    print(f"[{seq}] oem={oem_id} pages={len(pages)} cached={cached} documents, "
          f"device_matches={len(device_matches)} oem_matches={len(oem_matches)}")
    return True


def run(limit, dry_run, order="random", oem_id=None, workers=8, reprocess_all=False):
    """
    Backfill batch: fetch OEMs with at least one unscanned cached page
    (db.fetch_oems_with_unscanned_pages), process through a bounded thread
    pool. Same concurrency shape as document_backfill_pipeline.run: each
    worker owns its own DB connection, a shared stats dict is only ever
    mutated under stats_lock. Unlike that module, one OEM's unexpected
    exception is caught inside worker() and counted rather than allowed
    to propagate and kill the whole batch.
    """
    fetch_conn = get_connection()
    oems = db.fetch_oems_with_unscanned_pages(fetch_conn, limit, oem_id=oem_id, order=order,
                                               reprocess_all=reprocess_all)
    fetch_conn.close()

    stats = {"pages_scanned": 0, "zero_pages": 0, "zero_documents": 0, "oems_with_documents": 0,
              "documents_cached": 0, "device_staged": 0, "oem_staged": 0, "errors": 0}
    stats_lock = Lock()
    t0 = time.time()
    print(f"Fetched {len(oems)} OEM(s) with unscanned pages for product-page document backfill "
          f"(limit={limit}, dry_run={dry_run}, workers={workers})\n")

    def worker(i, oem_row):
        oem_id_ = oem_row["oem_id"]
        local_stats = {"pages_scanned": 0, "zero_pages": 0, "zero_documents": 0, "oems_with_documents": 0,
                        "documents_cached": 0, "device_staged": 0, "oem_staged": 0, "errors": 0}
        session = requests.Session()
        found = False
        conn = None
        try:
            conn = get_connection()
            found = process_oem_pages(conn, oem_id_, dry_run, local_stats, f"{i:>5}/{len(oems)}",
                                       session=session, reprocess_all=reprocess_all)
        except Exception as exc:
            local_stats["errors"] += 1
            print(f"[{i:>5}/{len(oems)}] oem={oem_id_} -> ERROR: {exc}")
        finally:
            if conn is not None:
                conn.close()
        with stats_lock:
            for k, v in local_stats.items():
                stats[k] += v
        return found

    found = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker, i, oem_row) for i, oem_row in enumerate(oems, 1)]
        for f in as_completed(futures):
            if f.result():
                found += 1

    elapsed = time.time() - t0
    print("\n" + "=" * 64)
    print(f"PRODUCT-PAGE DOCUMENT BACKFILL COMPLETE: {len(oems)} OEMs in {elapsed:.1f}s")
    print(f"  pages scanned:                {stats['pages_scanned']}")
    print(f"  OEMs with 0 unscanned pages:  {stats['zero_pages']}")
    print(f"  OEMs with >=1 document found: {stats['oems_with_documents']}")
    print(f"  total documents cached:       {stats['documents_cached']}")
    print(f"  zero documents found:         {stats['zero_documents']}")
    print(f"  device-level staged:          {stats['device_staged']}")
    print(f"  OEM-level staged:             {stats['oem_staged']}")
    print(f"  OEM-level errors:             {stats['errors']}")
    print("=" * 64)
    return stats
