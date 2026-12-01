"""
Backfill orchestrator for catalog.oem_catalog_cache (Approach B, see
../README.md "Why it's built this way", Tier C).

OEM-level, crawl-once, matching address/oem_contact_pipeline.py's exact
ThreadPoolExecutor + Lock shape (not photo_pipeline's device-level loop --
this table is OEM-keyed, one row of work per OEM, not per device). Scoped
to the wedge decided at the design review's Final Gate: OEMs with >=
min_devices devices (db.fetch_oems_for_catalog_backfill), since a crawl-once
investment there pays off across the most devices per OEM.

Domain resolution reuses the exact Tier 0 (validated website/email hint) ->
Tier 2 (search fallback) chain photo_pipeline.process_device already uses
for its own Tier C -- here it's one-shot per OEM (no oem_domain_cache dict
needed, since fetch_oems_for_catalog_backfill already yields each OEM at
most once per run).
"""
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

import requests

from common.db import get_connection
from common.discovery.oem_domain import domain_hint, domain_matches_oem, find_domain_via_search

from . import db
from .discovery.oem_catalog_crawl import crawl_and_cache_oem_catalog


def process_oem_backfill(conn, oem_info, dry_run, stats, seq, session=None):
    """
    Resolve oem_info's domain, then crawl-and-cache it once via
    crawl_and_cache_oem_catalog. Returns True if at least one page was
    cached (or would have been, under dry_run).
    """
    domain = domain_hint(oem_info["website"], oem_info["contact_company_email"])
    if domain and not domain_matches_oem(oem_info["oem_name"], domain):
        domain = None
    if not domain:
        domain = find_domain_via_search(oem_info["oem_name"])

    if not domain:
        stats["no_domain"] += 1
        print(f"[{seq}] oem={oem_info['oem_id']} "
              f"'{(oem_info['oem_name'] or '')[:28]:28s}' -> NO DOMAIN FOUND")
        return False

    cached = crawl_and_cache_oem_catalog(conn, oem_info["oem_id"], domain, session=session,
                                          dry_run=dry_run)
    if not dry_run and cached > 0:
        conn.commit()
    if cached == 0:
        stats["zero_pages"] += 1
        print(f"[{seq}] oem={oem_info['oem_id']} "
              f"'{(oem_info['oem_name'] or '')[:28]:28s}' -> domain={domain} EMPTY (0 pages)")
        return False

    stats["crawled"] += 1
    stats["pages_cached"] += cached
    print(f"[{seq}] oem={oem_info['oem_id']} "
          f"'{(oem_info['oem_name'] or '')[:28]:28s}' -> domain={domain} cached={cached} pages")
    return True


def run(limit, dry_run, order="random", oem_id=None, workers=8, min_devices=100,
        reprocess_all=False):
    """
    Backfill batch: fetch the wedge OEMs from db.fetch_oems_for_catalog_backfill,
    process through a bounded thread pool. Same concurrency shape as
    address/oem_contact_pipeline.run: each worker owns its own DB connection,
    a shared stats dict is only ever mutated under stats_lock.
    """
    fetch_conn = get_connection()
    oems = db.fetch_oems_for_catalog_backfill(fetch_conn, limit, oem_id=oem_id,
                                               min_devices=min_devices, order=order,
                                               reprocess_all=reprocess_all)
    fetch_conn.close()

    stats = {"crawled": 0, "zero_pages": 0, "no_domain": 0, "pages_cached": 0}
    stats_lock = Lock()
    t0 = time.time()
    print(f"Fetched {len(oems)} OEMs needing catalog backfill "
          f"(limit={limit}, min_devices={min_devices}, dry_run={dry_run}, workers={workers})\n")

    def worker(i, oem):
        local_stats = {"crawled": 0, "zero_pages": 0, "no_domain": 0, "pages_cached": 0}
        conn = None if dry_run else get_connection()
        session = requests.Session()
        try:
            found = process_oem_backfill(conn, oem, dry_run, local_stats,
                                          f"{i:>5}/{len(oems)}", session=session)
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
    print(f"BACKFILL COMPLETE: {len(oems)} OEMs in {elapsed:.1f}s")
    print(f"  OEMs crawled (>=1 page): {stats['crawled']}")
    print(f"  total pages cached:      {stats['pages_cached']}")
    print(f"  zero pages found:        {stats['zero_pages']}")
    print(f"  no domain found:         {stats['no_domain']}")
    if oems:
        print(f"  crawl hit rate:          {stats['crawled']}/{len(oems)} OEMs "
              f"({100*stats['crawled']/len(oems):.1f}%)")
    print("=" * 64)
    return stats
