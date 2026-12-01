"""
OEM-level orchestrator for Phase 2 document discovery: per OEM, crawl+cache
document-sitemap URLs (discovery/document_crawl.py), then match every
cached document against every device under that OEM (discovery/
document_match.py, identifier-only, no fuzzy) and write results to
catalog.device_asset_staging (device-level) or catalog.oem_document_staging
(OEM-level). Same ThreadPoolExecutor + Lock shape as
oem_catalog_backfill_pipeline.run -- see that module's docstring and
address/oem_contact_pipeline.py, the shape both mirror.

Domain resolution is reused, not re-run: db.fetch_oems_with_resolved_domain
only returns OEMs Phase 1's oem_catalog_cache backfill already crawled
successfully, and this module derives the domain from that cached URL
(urlparse(...).netloc) rather than calling
common.discovery.oem_domain.find_domain_via_search itself -- see the design
doc's "No new Startpage load, by construction".
"""
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from urllib.parse import urlparse

import requests

from common.db import get_connection

from . import db
from .discovery.document_crawl import crawl_and_cache_oem_documents
from .discovery.document_match import match_devices_against_documents


def process_oem_documents(conn, oem_info, dry_run, stats, seq, session=None):
    """
    Crawl-and-cache this OEM's documents, then match+stage every cached
    document against every device under it. Returns True if at least one
    document was cached (or would have been, under dry_run).
    """
    domain = urlparse(oem_info["sample_url"]).netloc.removeprefix("www.")
    oem_id = oem_info["oem_id"]

    cached = crawl_and_cache_oem_documents(conn, oem_id, domain, session=session, dry_run=dry_run)
    if not dry_run and cached > 0:
        conn.commit()
    if cached == 0:
        stats["zero_documents"] += 1
        print(f"[{seq}] oem={oem_id} domain={domain} -> EMPTY (0 documents)")
        return False

    stats["oems_crawled"] += 1
    stats["documents_cached"] += cached

    if dry_run:
        print(f"[{seq}] oem={oem_id} domain={domain} cached={cached} documents (dry-run, no staging)")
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
    print(f"[{seq}] oem={oem_id} domain={domain} cached={cached} documents, "
          f"device_matches={len(device_matches)} oem_matches={len(oem_matches)}")
    return True


def run(limit, dry_run, order="random", oem_id=None, workers=8, reprocess_all=False):
    """
    Backfill batch: fetch OEMs already domain-resolved by Phase 1
    (db.fetch_oems_with_resolved_domain), process through a bounded thread
    pool. Same concurrency shape as oem_catalog_backfill_pipeline.run: each
    worker owns its own DB connection, a shared stats dict is only ever
    mutated under stats_lock.
    """
    fetch_conn = get_connection()
    oems = db.fetch_oems_with_resolved_domain(fetch_conn, limit, oem_id=oem_id, order=order,
                                               reprocess_all=reprocess_all)
    fetch_conn.close()

    stats = {"oems_crawled": 0, "zero_documents": 0, "documents_cached": 0,
              "device_staged": 0, "oem_staged": 0, "errors": 0}
    stats_lock = Lock()
    t0 = time.time()
    print(f"Fetched {len(oems)} domain-resolved OEMs for document backfill "
          f"(limit={limit}, dry_run={dry_run}, workers={workers})\n")

    def worker(i, oem):
        local_stats = {"oems_crawled": 0, "zero_documents": 0, "documents_cached": 0,
                        "device_staged": 0, "oem_staged": 0, "errors": 0}
        conn = None if dry_run else get_connection()
        session = requests.Session()
        try:
            try:
                found = process_oem_documents(conn, oem, dry_run, local_stats, f"{i:>5}/{len(oems)}",
                                               session=session)
            except Exception as exc:
                local_stats["errors"] += 1
                print(f"[{i:>5}/{len(oems)}] oem={oem['oem_id']} -> ERROR: {exc}")
                found = False
        finally:
            if conn is not None:
                conn.close()
        with stats_lock:
            for k, v in local_stats.items():
                stats[k] += v
        return found

    found = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker, i, oem) for i, oem in enumerate(oems, 1)]
        for f in as_completed(futures):
            if f.result():
                found += 1

    elapsed = time.time() - t0
    print("\n" + "=" * 64)
    print(f"DOCUMENT BACKFILL COMPLETE: {len(oems)} OEMs in {elapsed:.1f}s")
    print(f"  OEMs crawled (>=1 document): {stats['oems_crawled']}")
    print(f"  total documents cached:      {stats['documents_cached']}")
    print(f"  zero documents found:        {stats['zero_documents']}")
    print(f"  device-level staged:         {stats['device_staged']}")
    print(f"  OEM-level staged:            {stats['oem_staged']}")
    print(f"  OEM-level errors:            {stats['errors']}")
    if oems:
        print(f"  crawl hit rate:               {stats['oems_crawled']}/{len(oems)} OEMs "
              f"({100*stats['oems_crawled']/len(oems):.1f}%)")
    print("=" * 64)
    return stats
