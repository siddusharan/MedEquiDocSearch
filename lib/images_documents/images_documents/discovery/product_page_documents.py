"""
Phase 2b document discovery: extracts document links directly from
already-cached OEM product pages, instead of relying on a declared
robots.txt document sitemap the way Phase 2's discovery/document_crawl.py
does (see docs/superpowers/specs/2026-07-30-phase2b-product-page-
document-links-design.md). Complementary, not a replacement -- Phase 2's
first at-scale run found a document sitemap for only 1 of 170 OEMs; most
OEMs that publish documentation link straight to a PDF from the product
page instead of declaring a separate sitemap for it.

Everything downstream of discovery (classify_document, the cache/staging
DB functions, device/OEM matching) is reused from Phase 2 unmodified --
only the discovery mechanism is new. No file is ever fetched here beyond
the already-cached product page's own HTML -- a discovered document's URL
is classified from its link text/filename alone, the document itself is
never touched, consistent with this project's "no file download" rule.
"""
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .. import db as images_db
from ..classification import classify_document
from .document_crawl import _filename_from_url
from .oem_catalog_crawl import PAGE_HEADERS, PAGE_TIMEOUT, _response_too_large

DOCUMENT_EXTENSIONS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip")


def _looks_like_document_link(path_lower):
    """
    True if a link's path ends in a real document extension. Originally
    also had a DOCUMENT_SITEMAP_HINTS keyword fallback (for extensionless
    download handlers like /download?file=123), removed after live data
    showed zero real occurrences of that pattern and 67/67 confirmed false
    positives from applying a sitemap-URL heuristic to arbitrary <a href>
    links on a page -- nav/footer links containing "resources"/"document"
    (a WordPress plugin's privacy policy, an HR employee-manual page, a
    marketing hub page) were being classified as real documents purely on
    a substring match. Unlike Phase 2's document_crawl.py (where
    DOCUMENT_SITEMAP_HINTS legitimately signals a *sitemap's own URL*,
    a different, narrower input class), an arbitrary page's outbound links
    need the higher-precision signal only -- a real file extension.
    """
    return any(path_lower.endswith(ext) for ext in DOCUMENT_EXTENSIONS)


def extract_document_links(html, base_url):
    """
    Every document-shaped <a href> on this already-fetched page, resolved
    to an absolute URL, deduplicated, paired with its visible link text.
    Off-host links are deliberately allowed (see this plan's Global
    Constraints) -- a document link found here is never fetched, only
    classified and cached as a URL string, so the same-host-only rule
    this codebase applies to *fetch targets* (sitemaps, sub-sitemaps)
    doesn't apply to a URL that's merely recorded. Never raises -- a
    single malformed href is simply not a match, not an exception.
    """
    soup = BeautifulSoup(html, "lxml")
    seen = set()
    links = []
    for a in soup.find_all("a", href=True):
        absolute = urljoin(base_url, a["href"])
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if not _looks_like_document_link(parsed.path.lower()):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        link_text = a.get_text(" ", strip=True) or None
        links.append((absolute, link_text))
    return links


def fetch_page_document_links(url, session=None):
    """
    Fetch `url` (an already-cached product page) and return
    extract_document_links's result, or None on any fetch failure --
    non-200, non-HTML content-type, an oversized response, or a network
    exception. Never raises, same convention as every discovery function
    in this codebase. Reuses oem_catalog_crawl's PAGE_HEADERS/PAGE_TIMEOUT
    (same honest-UA, no new headers) and _response_too_large (same size
    cap, not reimplemented).
    """
    getter = session or requests
    try:
        resp = getter.get(url, headers=PAGE_HEADERS, timeout=PAGE_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return None
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
        return None
    if _response_too_large(resp):
        return None
    return extract_document_links(resp.text, resp.url)


def scan_oem_pages_for_documents(conn, oem_id, pages, session=None, dry_run=False):
    """
    For each of this OEM's not-yet-scanned cached pages (Task 1's
    fetch_unscanned_pages_for_oem shape: {"cache_id", "url"}), fetch it,
    extract document links, classify each one, and cache the classified
    ones (source_type='document', same as Phase 2's sitemap path) via the
    exact same db.upsert_oem_catalog_document Phase 2 already built. Every
    page -- whether its own fetch succeeded or failed, and whether any
    link on it classified or not -- gets marked scanned via
    db.mark_page_doc_links_scanned, so a permanently-broken page URL is
    never retried forever (no negative cache, same tradeoff
    deep_crawl_distributors.py's own docstring documents for its
    unstorable handles). Returns the number of documents cached across
    every page. Never raises on a single page/link's failure.

    dry_run=True still performs every fetch so a dry-run backfill
    exercises real crawl behavior, but skips both the
    upsert_oem_catalog_document write and the mark-scanned write --
    same "discovery always runs, only the write is gated" convention as
    Phase 2's crawl_and_cache_oem_documents.
    """
    cached = 0
    for page in pages:
        links = fetch_page_document_links(page["url"], session=session)
        if links is None:
            if not dry_run:
                images_db.mark_page_doc_links_scanned(conn, page["cache_id"], "")
            continue

        doc_urls = []
        for absolute_url, link_text in links:
            filename = _filename_from_url(absolute_url)
            result = classify_document(url=absolute_url, title=link_text or filename, link_text=link_text)
            if result is None:
                continue
            category, _method, _reasons = result
            if not dry_run:
                images_db.upsert_oem_catalog_document(
                    conn, oem_id, absolute_url, link_text or filename, category)
            doc_urls.append(absolute_url)
            cached += 1

        if not dry_run:
            images_db.mark_page_doc_links_scanned(conn, page["cache_id"], ",".join(doc_urls))
    return cached
