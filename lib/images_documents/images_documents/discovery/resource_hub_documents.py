"""
Phase 2c: resource-hub second-hop crawl. Complementary to Phase 2b's
direct product-page document-link extraction (discovery/
product_page_documents.py): instead of discarding links whose path looks
like a document hub/index page (e.g. "/resources?type=ifu",
"/download-center") -- exactly what Phase 2b's own extract_document_links
now excludes, per its false-positive fix, since those pages aren't
documents themselves -- this module treats them as a discovery entry
point instead.

For each of an OEM's already-cached product pages (the same URLs Phase
2b's scan_oem_pages_for_documents already processes), this re-fetches the
page and extracts any hub-page-shaped outbound links, deduplicates them
across the whole OEM (many product pages typically link to the same one
or two hub pages, e.g. a single site-wide "/resources" page), then
fetches each distinct hub page once and extracts ITS outbound document
links via Phase 2b's own extract_document_links, reused unmodified. A hub
page's own link text is often far richer than a generic product-page link
("RS85 Ultrasound System Manual" vs "Download"), so this tends to surface
higher-signal matches than the direct per-page scan alone.

Deliberately a separate re-fetch of each product page rather than a
change to product_page_documents.fetch_page_document_links's contract --
that function is already reviewed and already run at scale; this module
adds a second pass instead of touching it. No file is ever fetched beyond
a hub page's own HTML -- a discovered document's URL is classified from
its link text/filename alone, same "no file download" rule as every other
discovery module in this project.
"""
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .. import db as images_db
from ..classification import classify_document
from .document_crawl import _filename_from_url
from .oem_catalog_crawl import PAGE_HEADERS, PAGE_TIMEOUT, _response_too_large
from .product_page_documents import extract_document_links

# Same keyword set the old (buggy) product-page classifier used to accept
# as a document itself -- repurposed here as a discovery signal instead
# of a classification signal: a hub page is a place to look for real
# documents, never a document itself.
HUB_PAGE_HINTS = ("resources", "resource", "documents", "document", "downloads", "download")
MAX_HUB_PAGES_PER_OEM = 10  # cap how many distinct hub pages one OEM's crawl follows
# Cap how many of the OEM's cached product pages the outer loop below will
# re-fetch while *looking* for a hub link -- found live 2026-09-21 (Ablenet,
# oem_id 6680): an OEM whose product pages never happen to link to a hub
# page has no other exit from that loop, so with hundreds of cached pages
# each costing up to PAGE_TIMEOUT on a slow/unresponsive one, the scan ran
# 45+ minutes for zero results before this cap existed. MAX_HUB_PAGES_PER_OEM
# alone doesn't bound this: it only caps hub pages *found*, not source pages
# *scanned* when none are ever found.
MAX_SOURCE_PAGES_SCANNED_PER_OEM = 40


def _looks_like_hub_page(path_lower):
    """True if a link's path is shaped like a document index/hub page."""
    return any(hint in path_lower for hint in HUB_PAGE_HINTS)


def extract_hub_page_links(html, base_url):
    """
    Every distinct hub-page-shaped <a href> on this already-fetched page.
    Off-host allowed, same reasoning as Phase 2b's extract_document_links
    -- a hub page found here gets fetched (to look for real documents on
    it), but real documents are still never downloaded, only classified
    and cached. Deduplicated within the page. Never raises.
    """
    soup = BeautifulSoup(html, "lxml")
    seen = set()
    links = []
    for a in soup.find_all("a", href=True):
        absolute = urljoin(base_url, a["href"])
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if not _looks_like_hub_page(parsed.path.lower()):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        links.append(absolute)
    return links


def fetch_hub_page_links(url, session=None):
    """
    Fetch an already-cached product page and extract its hub-page-shaped
    outbound links. Returns [] on any fetch failure -- non-200, non-HTML
    content-type, an oversized response, or a network exception. Never
    raises.
    """
    getter = session or requests
    try:
        resp = getter.get(url, headers=PAGE_HEADERS, timeout=PAGE_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return []
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
        return []
    if _response_too_large(resp):
        return []
    return extract_hub_page_links(resp.text, resp.url)


def fetch_hub_page_document_links(hub_url, session=None):
    """
    Fetch a candidate hub page and extract its own outbound document
    links via Phase 2b's extract_document_links, reused unmodified.
    Returns [] on any fetch failure. Never raises.
    """
    getter = session or requests
    try:
        resp = getter.get(hub_url, headers=PAGE_HEADERS, timeout=PAGE_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return []
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
        return []
    if _response_too_large(resp):
        return []
    return extract_document_links(resp.text, resp.url)


def scan_oem_hub_pages_for_documents(conn, oem_id, pages, session=None, dry_run=False):
    """
    For this OEM's already-cached product pages, find hub-page-shaped
    outbound links, deduplicate across the whole OEM (capped at
    MAX_HUB_PAGES_PER_OEM), fetch each distinct hub page once, and
    classify+cache its own document links the same way Phase 2b's
    scan_oem_pages_for_documents does (same upsert_oem_catalog_document,
    same classify_document). Returns the number of documents cached.
    Never raises on a single page/hub/link's failure.

    Scans at most MAX_SOURCE_PAGES_SCANNED_PER_OEM of `pages` looking for a
    hub link, regardless of how many are given -- see that constant's
    docstring for the real hang this bounds (an OEM with many cached pages
    and no hub link anywhere ran 45+ minutes before this cap existed).

    dry_run=True still performs every fetch so a dry-run backfill
    exercises real crawl behavior, but skips the
    upsert_oem_catalog_document write -- same convention as every other
    discovery function here.
    """
    hub_urls = []
    seen_hub_urls = set()
    pages = pages[:MAX_SOURCE_PAGES_SCANNED_PER_OEM]
    for page in pages:
        if len(hub_urls) >= MAX_HUB_PAGES_PER_OEM:
            break
        for hub_url in fetch_hub_page_links(page["url"], session=session):
            if hub_url not in seen_hub_urls:
                seen_hub_urls.add(hub_url)
                hub_urls.append(hub_url)
            if len(hub_urls) >= MAX_HUB_PAGES_PER_OEM:
                break

    cached = 0
    for hub_url in hub_urls:
        links = fetch_hub_page_document_links(hub_url, session=session)
        for absolute_url, link_text in links:
            filename = _filename_from_url(absolute_url)
            result = classify_document(url=absolute_url, title=link_text or filename, link_text=link_text)
            if result is None:
                continue
            category, _method, _reasons = result
            if not dry_run:
                images_db.upsert_oem_catalog_document(
                    conn, oem_id, absolute_url, link_text or filename, category)
            cached += 1
    return cached
