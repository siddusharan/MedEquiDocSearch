"""
Per-device document coverage: a target-found/max-processed loop
(cost/cost/price_pipeline.py's exact shape) instead of Phase 2/2b/2c's
OEM-batch schedule. Reuses every discovery/matching function Phase 1/2/2b/2c
already built, unmodified -- this module is orchestration only.

Tier A (cache-only, free): match an OEM's still-uncovered devices against
whatever's already cached for it. Tier B (live, on-demand, OEM-scoped):
runs whenever Tier A left ANY device in the group uncovered (not only when
it covered zero devices -- a group where Tier A's cache already covers 1 of
50 devices must still crawl for the other 49, or coverage silently caps at
whatever was already cached), and only crawls/resolves exactly as much
as this OEM still needs (never-crawled -> resolve+crawl via Phase 1;
crawled-but-no-documents -> Phase 2/2b/2c). A device still uncovered after
both tiers gets an explicit asset_type='Other', confidence='none' marker
(mirrors photo_pipeline.py's own empty-result convention) so
fetch_devices_needing_asset's NOT EXISTS check stops re-selecting it --
without this the loop would never converge. This empty marker is only
ever written when use_web=True: under --no-web (Tier A cache-only, no
live crawl at all) a device was never given a real chance at Tier B, so
it's left unmarked -- not permanently "tried every tier, found nothing"
-- and remains eligible for a normal use_web=True run later without
needing --reprocess-none.

Zero new Startpage load: domain resolution only ever uses domain_hint
(oem_details.website / contact_company_email, pure string logic) +
domain_matches_oem (pure fuzzy-name check) -- never
find_domain_via_search. An OEM neither already resolves to a domain via
those, and has no oem_site pages, is left for a future run (once, e.g.,
address/'s own resolution or a website value lands), not searched for.
"""
import json
import time
from pathlib import Path

import requests

from common.db import get_connection
from common.discovery.oem_domain import domain_hint, domain_matches_oem

from . import db
from .discovery.document_crawl import crawl_and_cache_oem_documents
from .discovery.document_match import (
    DEVICE_ONLY_CATEGORIES,
    DEVICE_WITH_OEM_FALLBACK_CATEGORIES,
    OEM_ONLY_CATEGORIES,
    match_devices_against_documents,
)
from .discovery.oem_catalog_crawl import crawl_and_cache_oem_catalog
from .discovery.product_page_documents import scan_oem_pages_for_documents
from .discovery.resource_hub_documents import scan_oem_hub_pages_for_documents

# The 10 real classify_document categories, plus 'Other' -- 'Other' is
# never a real classification (see classification.py), but it's a valid
# device_asset_staging.asset_type CHECK-constraint value (confirmed live),
# used exclusively as the "tried every tier, found nothing" sentinel. It
# MUST be in this list: fetch_devices_needing_asset's NOT EXISTS check only
# excludes a device for asset_type values present in the list it's called
# with, so an 'Other' marker row is invisible to future re-selection
# otherwise, and the loop would never converge.
DOCUMENT_ASSET_TYPES = sorted(
    DEVICE_ONLY_CATEGORIES | DEVICE_WITH_OEM_FALLBACK_CATEGORIES | OEM_ONLY_CATEGORIES
) + ["Other"]

# Chunk size for the device-fetching loop -- must match the size used by
# dry_run validation to prevent re-fetching the same device pool in
# dry_run mode where writes never happen.
CHUNK_SIZE = 200

# Path-relevance vocabulary for oem_catalog_crawl.fetch_sitemap_urls's
# priority_hints, used only by this pipeline's Tier B case-1 crawl.
# CATALOG_PATHS (products/shop/catalog/...) is the right vocabulary for
# the photo pipeline's product-page discovery, but real document content
# doesn't live under those paths -- confirmed live on zirkonzahn.com,
# whose entire download-section lives under /download-section/*, none of
# which contains "product". Without this, a raw sitemap-order truncation
# never reaches it regardless of page budget (see oem_catalog_crawl's
# _rank_by_hints docstring for the exact case).
DOCUMENT_PATH_HINTS = (
    "download", "resource", "document", "manual", "support",
    "ifu", "instruction", "literature", "technical", "brochure",
)

# Page budget for this pipeline's Tier B case-1 crawl specifically --
# higher than oem_catalog_crawl.DEFAULT_MAX_PAGES (30) since a document-
# oriented crawl is paired with DOCUMENT_PATH_HINTS ranking rather than
# raw sitemap order, so a larger budget buys real additional coverage
# instead of just more low-relevance pages. Scoped to this call site only
# -- the photo pipeline and oem_catalog_backfill_pipeline.py keep the
# original default.
DOCUMENT_MAX_PAGES = 100

# Fixed-path fallback probed alongside oem_catalog_crawl.CATALOG_PATHS when
# an OEM's site has no sitemap.xml at all -- CATALOG_PATHS is a
# product/shop vocabulary built for the photo pipeline (see its own
# docstring) and confirmed live (2026-09-14 Phase 3 sample, 18 sites) to
# find nothing on sites whose real content lives under a support/downloads
# section instead of a shop. Passed as crawl_and_cache_oem_catalog's
# extra_paths, additive to CATALOG_PATHS, not a replacement -- a site can
# have both a shop and a support section. Seeds oem_catalog_cache with the
# pages most likely to carry outbound document links, which directly feeds
# Phase 2b's per-page document-link scan (product_page_documents.py) and
# Phase 2c's hub-page hop (resource_hub_documents.py) -- both already
# operate on whatever's cached as source_type='oem_site', regardless of
# which fallback path found it.
DOCUMENT_HUB_FALLBACK_PATHS = (
    "/support", "/resources", "/downloads", "/documentation",
    "/manuals", "/technical-support", "/literature",
)


def _has_oem_site_pages(conn, oem_id):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM catalog.oem_catalog_cache WHERE oem_id = %s AND source_type = 'oem_site' LIMIT 1",
            (oem_id,),
        )
        return cur.fetchone() is not None


def _oem_sample_domain(conn, oem_id):
    """A domain this OEM is already known to be reachable at -- derived
    from one of its own cached oem_site rows, same
    urlparse(sample_url).netloc pattern document_backfill_pipeline.py
    already uses. Returns None if no oem_site row exists yet (caller must
    have run case 1 first in that situation)."""
    from urllib.parse import urlparse
    with conn.cursor() as cur:
        cur.execute(
            "SELECT url FROM catalog.oem_catalog_cache WHERE oem_id = %s AND source_type = 'oem_site' LIMIT 1",
            (oem_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return urlparse(row[0]).netloc.removeprefix("www.")


# Multi-source document discovery (2026-09-18, see docs/2026-09-08-oem-
# document-pipeline-status.md): an OEM's own oem_details.website is not
# the only place its documents can live -- a resolved parent company's
# site, or a family-sibling OEM's own confirmed site, can carry the same
# underlying manufacturer's documents under a different domain. Both
# sources are read-only, static/DB lookups (never a fresh unverified
# search), loaded once per process and cached module-level -- repeated
# per-OEM calls during a real run don't re-parse the file every time.
_PARENT_RESOLUTION_PATH = (
    Path(__file__).resolve().parents[2] / "one_time_buy_oem_pipeline"
    / "results" / "oem_parent_resolution.json"
)
_FAMILIES_XLSX_PATH = Path(__file__).resolve().parents[2] / "docs" / "2026-09-02-oem-families.xlsx"

_parent_websites_cache = None
_family_members_cache = None


def _load_parent_websites():
    """
    {oem_id: parent_website} for every OEM the FDA 510(k) parent lookup
    (one_time_buy_oem_pipeline/scripts/resolve_parent_websites.py) resolved
    a website for. Lazily loaded once per process; a missing/unreadable
    file (this module running outside a checkout that has
    one_time_buy_oem_pipeline/'s results, or before that pipeline has ever
    run) just means no parent fallback is available for anyone this run --
    never raises, same degrade-gracefully convention as every other
    discovery function in this module.
    """
    global _parent_websites_cache
    if _parent_websites_cache is None:
        _parent_websites_cache = {}
        try:
            data = json.loads(_PARENT_RESOLUTION_PATH.read_text())
            for oem_id_str, row in data.items():
                site = row.get("parent_website") if isinstance(row, dict) else None
                if not site:
                    continue
                try:
                    _parent_websites_cache[int(oem_id_str)] = site
                except (TypeError, ValueError):
                    continue
        except (OSError, ValueError):
            pass
    return _parent_websites_cache


def _load_family_members():
    """
    {oem_id: [other oem_ids sharing its family_id]} from the families
    workbook (same source one_time_buy_oem_pipeline/scripts/
    build_segment_website_sheet.py's load_families_xlsx reads) -- used
    only to find sibling oem_ids; each sibling's own website is looked up
    live via db.fetch_oem_website_by_id rather than trusting the
    workbook's own cached 'website_on_file' column, which can be stale.
    Lazily loaded once per process; never raises (missing file/sheet/
    columns just means no sibling fallback this run).
    """
    global _family_members_cache
    if _family_members_cache is None:
        _family_members_cache = {}
        try:
            from openpyxl import load_workbook
            wb = load_workbook(_FAMILIES_XLSX_PATH, read_only=True)
            ws = wb["oems"]
            rows = ws.iter_rows(values_only=True)
            header = list(next(rows))
            idx = {name: i for i, name in enumerate(header)}
            by_family = {}
            for row in rows:
                oid, fam = row[idx["oem_id"]], row[idx["family_id"]]
                if oid is None or fam is None:
                    continue
                by_family.setdefault(fam, []).append(int(oid))
            for members in by_family.values():
                for oid in members:
                    _family_members_cache[oid] = [m for m in members if m != oid]
        except Exception:
            pass
    return _family_members_cache


def _candidate_domains(conn, oem_id, website):
    """
    Ordered list of domains worth trying for this OEM's documents: its own
    website first (unchanged single-domain behavior when neither extra
    source has anything), then a resolved parent company's site, then any
    family-sibling OEM's own website -- deduped, normalized to a bare host
    via domain_hint. Callers only fall through past index 0 when the
    primary domain yields zero cached documents (see process_oem_group) --
    this function itself does no crawling, just enumerates candidates.
    """
    domains = []
    seen = set()

    def _add(url_or_domain):
        d = domain_hint(url_or_domain, None)
        if d and d not in seen:
            seen.add(d)
            domains.append(d)

    _add(website)

    parent_site = _load_parent_websites().get(oem_id)
    if parent_site:
        _add(parent_site)

    for sibling_id in _load_family_members().get(oem_id, []):
        _add(db.fetch_oem_website_by_id(conn, sibling_id))

    return domains


def _try_additional_domain(conn, oem_id, domain, session, dry_run):
    """
    Tries exactly one alternate domain (a resolved parent or family-
    sibling site, from _candidate_domains) for this OEM's documents.
    Skips straight to the document-sitemap crawl + Phase 2b/2c hub scan --
    no case-1 oem_site product-page crawl or domain_matches_oem re-check,
    since this domain is already known-real (an independently-resolved
    parent website, or another oem_details row's own confirmed website),
    unlike a fresh unverified scout candidate. Returns True if this domain
    yielded at least one cached document (so the caller knows to re-run
    Tier A's match against the newly-cached rows).
    """
    crawl_and_cache_oem_documents(conn, oem_id, domain, session=session, dry_run=dry_run)
    if not dry_run:
        conn.commit()
    pages = db.fetch_unscanned_pages_for_oem(conn, oem_id)
    scan_oem_pages_for_documents(conn, oem_id, pages, session=session, dry_run=dry_run)
    scan_oem_hub_pages_for_documents(conn, oem_id, pages, session=session, dry_run=dry_run)
    if not dry_run:
        conn.commit()
    return bool(db.fetch_cached_documents_for_oem(conn, oem_id))


def process_oem_group(conn, oem_id, oem_name, website, contact_company_email,
                       devices, use_web, dry_run, stats, session=None):
    """
    Cover as many of `devices` (all belonging to oem_id) as possible via
    Tier A (cache-only match), then Tier B (on-demand crawl) if Tier A
    left any device in the group uncovered and use_web=True -- a partial
    Tier A hit (some, not all, devices matched) still triggers Tier B for
    the rest of the group, not just a zero-hit group. Devices still
    uncovered after both tiers get an explicit empty marker, but only
    when use_web=True -- under use_web=False (--no-web, Tier A cache-only)
    a device was never given a real chance at Tier B, so it's left
    unmarked rather than permanently flagged "tried every tier, found
    nothing", and remains eligible for a future use_web=True run without
    needing --reprocess-none. The marker write is also skipped entirely
    under dry_run, same "discovery runs, writes are gated" convention as
    every pipeline today. Returns the number of devices newly covered in
    this call.
    """
    session = session or requests.Session()

    def _try_tier_a():
        cached_documents = db.fetch_cached_documents_for_oem(conn, oem_id)
        if not cached_documents:
            return set()
        # oem_name enables discovery/document_match.py's product-family
        # fallback pass (2026-09-18, "Bucket C") -- tried only when the
        # exact-identifier pass found nothing for a document, tagged
        # match_method='product_family' on the returned document so it's
        # staged at a lower confidence, never blended with an exact hit.
        device_matches, oem_matches = match_devices_against_documents(
            devices, cached_documents, oem_name=oem_name)
        covered_ids = set()
        for document, device in device_matches:
            if not dry_run:
                is_family_match = document.get("match_method") == "product_family"
                db.upsert_device_asset(
                    conn, device["device_id"], oem_id, document["document_category"],
                    document["url"], document["title"], None, None, None,
                    document.get("match_method", "identifier_token_match"),
                    "medium" if is_family_match else "high",
                    [f"{'product-family' if is_family_match else 'identifier'} match "
                     f"on document {document['url']} (coverage pipeline)"],
                )
            covered_ids.add(device["device_id"])
        for document in oem_matches:
            if not dry_run:
                # Unmatched Reference rows (2026-09-18) carry their real
                # category alongside the staging category -- prefix the
                # title so a reviewer sees what kind of document this
                # actually is at a glance, without a schema change beyond
                # the CHECK-widening migration itself.
                original_category = document.get("original_document_category")
                title = (f"[{original_category}] {document['title']}"
                         if original_category and document.get("title") else document["title"])
                db.upsert_oem_document_staging(
                    conn, oem_id, document["document_category"], document["url"], title, None,
                )
        if not dry_run and (device_matches or oem_matches):
            conn.commit()
        return covered_ids

    covered = _try_tier_a()

    if len(covered) < len(devices) and use_web:
        # site_known tracks whether this OEM has (or, after a successful
        # case-1 domain resolution, now has a matching domain for) Phase 2 to
        # run against -- an OEM that starts with none AND fails to resolve a
        # domain search-free (no website/email hint, or domain_matches_oem
        # rejects it) must fall straight through to the empty marker below,
        # never reaching Phase 2 at all.
        site_known = _has_oem_site_pages(conn, oem_id)
        resolved_domain = None
        domain = None  # set below when site_known; tracked here so the
        # multi-source fallback after this block can tell which domain
        # (if any) was already tried and skip re-trying it.
        if not site_known:
            resolved_domain = domain_hint(website, contact_company_email)
            if resolved_domain and domain_matches_oem(oem_name, resolved_domain):
                crawl_and_cache_oem_catalog(
                    conn, oem_id, resolved_domain, session=session, dry_run=dry_run,
                    max_pages=DOCUMENT_MAX_PAGES, priority_hints=DOCUMENT_PATH_HINTS,
                    extra_paths=DOCUMENT_HUB_FALLBACK_PATHS,
                )
                if not dry_run:
                    conn.commit()
                site_known = True
            else:
                resolved_domain = None

        if site_known:
            # Prefer the domain just resolved above over re-deriving it from
            # oem_site cache rows -- crawl_and_cache_oem_catalog can
            # legitimately cache zero pages (nothing on the examined pages
            # had a title/image) while still having crawled a real,
            # confirmed-matching domain. Phase 2 (crawl_and_cache_oem_
            # documents) only needs the domain string, not a cached page, so
            # falling through to _oem_sample_domain here would silently skip
            # Phase 2/2b/2c for every OEM whose Tier B case-1 crawl found
            # pages but none worth caching -- confirmed live: Biomet
            # Orthopedics (oem_id=2161) has a real, robots.txt-declared
            # pdf-sitemap.xml (1,722 documents) but zero oem_catalog_cache
            # rows of any source_type, meaning Phase 2 never got a chance to
            # even try it.
            domain = resolved_domain or _oem_sample_domain(conn, oem_id)
            if domain:
                crawl_and_cache_oem_documents(conn, oem_id, domain, session=session, dry_run=dry_run)
                if not dry_run:
                    conn.commit()
                # Always run Phase 2b/2c, even with zero unscanned pages this
                # call -- they're cheap no-ops on an empty list, and Phase
                # 2c (hub-page discovery) is not strictly gated on Phase 2b
                # having found pages of its own.
                pages = db.fetch_unscanned_pages_for_oem(conn, oem_id)
                scan_oem_pages_for_documents(conn, oem_id, pages, session=session, dry_run=dry_run)
                scan_oem_hub_pages_for_documents(conn, oem_id, pages, session=session, dry_run=dry_run)
                if not dry_run:
                    conn.commit()
                covered = _try_tier_a()

        # Multi-source fallback (2026-09-18, see docs/2026-09-08-oem-
        # document-pipeline-status.md): the OEM's own site is only ONE
        # place its documents can live -- if it yielded zero documents at
        # all (not just zero matches for these devices; a site with real
        # documents that simply don't cover this device batch is a
        # different, already-handled case), try a resolved parent
        # company's site or a family-sibling OEM's own confirmed site
        # before giving up. Stops at the first candidate that yields >=1
        # document -- this is a discovery fallback, not an exhaustive
        # multi-site crawl of every OEM every run.
        if len(covered) < len(devices) and not db.fetch_cached_documents_for_oem(conn, oem_id):
            for extra_domain in _candidate_domains(conn, oem_id, website)[1:]:
                if extra_domain == domain:
                    continue
                if _try_additional_domain(conn, oem_id, extra_domain, session, dry_run):
                    covered = _try_tier_a()
                    break

    if not dry_run and use_web:
        for device in devices:
            if device["device_id"] in covered:
                continue
            try:
                db.upsert_device_asset(
                    conn, device["device_id"], oem_id, "Other", None, None, None, None, None,
                    None, "none", ["no document found (coverage pipeline, all tiers exhausted)"],
                )
            except Exception as exc:
                # Never let one device's empty-marker write take down the
                # whole OEM group -- same "never raise on a single item's
                # failure" convention as every discovery function this
                # module calls (crawl_and_cache_oem_catalog,
                # scan_oem_pages_for_documents, mark_page_doc_links_scanned,
                # etc). Worst case: this device is re-selected and retried
                # by a future run instead of converging immediately.
                print(f"device={device['device_id']} oem={oem_id} -> "
                      f"empty-marker write failed: {exc}")
        conn.commit()

    return len(covered)


def run(target_found, max_processed, dry_run=False, order="random", oem_id=None,
        use_web=True, reprocess_none=False, workers=1, require_scout=False):
    """
    Keep pulling chunks of devices needing document coverage
    (db.fetch_devices_needing_asset, scoped to DOCUMENT_ASSET_TYPES) and
    processing them, grouped by OEM, until `found` devices are newly
    covered, `max_processed` have been tried, or the catalog runs dry.
    Same chunking/exit shape as cost/cost/price_pipeline.py's run().

    One OEM group's unexpected exception is caught and counted under
    stats["errors"] rather than allowed to kill the whole run -- same
    resilience fix product_page_document_pipeline.py's worker() already
    applies to its own per-OEM processing.
    """
    if target_found is not None and dry_run:
        if oem_id is None or max_processed > CHUNK_SIZE:
            raise SystemExit(
                "target-found mode must write to DB (remove --dry-run); "
                "single-OEM dry-run smoke tests are only allowed when --max-processed <= "
                f"{CHUNK_SIZE} (use --oem with a small --max-processed, or drop --dry-run)"
            )

    conn = get_connection()
    stats = {"found": 0, "processed": 0, "errors": 0}
    attempted = set()
    t0 = time.time()

    while stats["found"] < target_found and stats["processed"] < max_processed:
        remaining = max_processed - stats["processed"]
        devices = db.fetch_devices_needing_asset(
            conn, min(CHUNK_SIZE, remaining), oem_id=oem_id, order=order,
            asset_types=DOCUMENT_ASSET_TYPES, reprocess_none=reprocess_none,
            exclude_device_ids=attempted, require_scout=require_scout,
        )
        if not devices:
            print("\n(ran out of devices needing document coverage)")
            break

        groups = {}
        for d in devices:
            groups.setdefault(d["oem_id"], []).append(d)

        for group_oem_id, group_devices in groups.items():
            sample = group_devices[0]
            try:
                covered = process_oem_group(
                    conn, group_oem_id, sample["oem_name"], sample.get("website"),
                    sample.get("contact_company_email"), group_devices, use_web, dry_run, stats,
                )
            except Exception as exc:
                stats["errors"] += 1
                covered = 0
                conn.rollback()
                print(f"oem={group_oem_id} -> ERROR: {exc}")
            stats["found"] += covered
            attempted.update(device["device_id"] for device in group_devices)
            stats["processed"] += len(group_devices)
            print(f"[found {stats['found']:>4}/{target_found} | tried {stats['processed']:>5}] "
                  f"oem={group_oem_id} devices={len(group_devices)} covered={covered}")
            if stats["found"] >= target_found or stats["processed"] >= max_processed:
                break

        if dry_run:
            break

    elapsed = time.time() - t0
    conn.close()
    print("\n" + "=" * 64)
    print(f"DOCUMENT COVERAGE COMPLETE: {stats['processed']} devices tried in {elapsed:.1f}s")
    print(f"  covered: {stats['found']}")
    if stats["errors"]:
        print(f"  OEM-level errors: {stats['errors']}")
    if stats["processed"]:
        print(f"  hit rate: {stats['found']}/{stats['processed']} "
              f"({100*stats['found']/stats['processed']:.1f}%)")
    print("=" * 64)
    return stats
