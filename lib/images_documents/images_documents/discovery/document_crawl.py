"""
Phase 2 document discovery: generalizes oem_catalog_crawl.py's crawl-once
pattern to also follow document-flavored Sitemap: entries declared in an
OEM's robots.txt (see docs/superpowers/specs/2026-07-29-phase2-document-
discovery-design.md, "Discovery (shared by both tracks)"). Phase 1's
fetch_sitemap_urls only ever looks at the implicit /sitemap.xml -- this
module reads robots.txt's explicit Sitemap: directives instead, since a
document sitemap is routinely a *separate* declared sitemap (real example
from live research: zimmerbiomet.com/robots.txt lists both its regular
product sitemap and `Sitemap: https://www.zimmerbiomet.com/en/pdf-
sitemap.xml`). Reuses oem_catalog_crawl's XXE-safe XML parsing helpers
directly rather than duplicating them (same underscore-prefixed
cross-module import convention as oem_catalog_crawl.py importing from
extraction/photo.py).

No file is ever fetched here beyond the sitemap XML itself -- a document
URL's own filename/path is the only signal classify_document sees, unlike
crawl_and_cache_oem_catalog's product-page crawl (which fetches each page
for its title/image). Consistent with this project's "no file download"
rule: even HEAD-requesting every document URL to confirm it resolves would
add per-OEM network cost with no offsetting precision gain, since
classification only ever reads the URL/filename regardless.
"""
from urllib.parse import unquote, urlparse

import requests
from lxml import etree

from .. import db as images_db
from ..classification import classify_document
from .oem_catalog_crawl import (
    HEADERS,
    MAX_SITEMAP_INDEX_FANOUT,
    REQUEST_TIMEOUT,
    _extract_locs,
    _parse_xml_safely,
    _response_too_large,
    fetch_sitemap_urls,
)

ROBOTS_TIMEOUT = 8
MAX_ROBOTS_BYTES = 200_000  # a robots.txt this large is not a real robots.txt
MAX_DOCUMENT_SITEMAPS = 5  # cap how many document-flavored sitemaps one OEM's robots.txt can trigger
MAX_DOCUMENT_URLS = 500  # cap how many document URLs a single OEM's crawl returns

# A Sitemap: URL is worth fetching as a *document* sitemap only if its own
# path/filename hints at non-product content -- most OEM robots.txt files
# list several sitemaps (products, blog, pages, ...) and only the
# document-flavored ones are relevant here.
DOCUMENT_SITEMAP_HINTS = ("pdf", "document", "resource", "download")


def fetch_robots_sitemaps(domain, session=None):
    """
    Fetch `domain`/robots.txt and return every `Sitemap:` URL whose own
    path/filename contains a DOCUMENT_SITEMAP_HINTS keyword (case-
    insensitive), capped at MAX_DOCUMENT_SITEMAPS. Returns [] on any fetch
    failure, a non-200 response, an oversized response, or a robots.txt
    with no matching Sitemap: line -- never raises, same convention as
    every other discovery function in this codebase.
    """
    getter = session or requests
    url = f"https://{domain}/robots.txt"
    try:
        resp = getter.get(url, headers=HEADERS, timeout=ROBOTS_TIMEOUT)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    if len(resp.content) > MAX_ROBOTS_BYTES:
        return []

    sitemaps = []
    for line in resp.text.splitlines():
        line = line.strip()
        if not line.lower().startswith("sitemap:"):
            continue
        sitemap_url = line.split(":", 1)[1].strip()
        if not sitemap_url:
            continue
        path = urlparse(sitemap_url).path.lower()
        if any(hint in path for hint in DOCUMENT_SITEMAP_HINTS):
            sitemaps.append(sitemap_url)
    return sitemaps[:MAX_DOCUMENT_SITEMAPS]


def _add_locs(locs, urls, seen, max_urls):
    """Append each not-yet-seen loc to `urls`/`seen` in place, stopping (and
    returning True) once max_urls is reached. Shared by both the urlset and
    sitemapindex branches of fetch_document_sitemap_urls so dedup/cap logic
    lives in exactly one place."""
    for loc in locs:
        if loc not in seen:
            seen.add(loc)
            urls.append(loc)
        if len(urls) >= max_urls:
            return True
    return False


def fetch_document_sitemap_urls(domain, session=None, max_urls=MAX_DOCUMENT_URLS):
    """
    fetch_robots_sitemaps, then fetch and parse each result the same
    XXE-safe way oem_catalog_crawl.fetch_sitemap_urls does (reuses
    _parse_xml_safely/_extract_locs/_response_too_large directly). Handles
    both sitemap shapes, same as fetch_sitemap_urls: a plain <urlset> of
    document URLs, and a <sitemapindex> of other sitemaps (followed one
    level deep, up to MAX_SITEMAP_INDEX_FANOUT same-host sub-sitemaps --
    real example: zimmerbiomet.com's pdf-sitemap.xml is large enough that a
    site like it could plausibly split it into a sitemapindex). Off-host
    sitemap URLs are skipped at both the top-level (robots.txt Sitemap:
    entries) and sub-sitemap (sitemapindex <loc> entries) level -- same
    same-host-only rule, for the same reason (an OEM's robots.txt or
    sitemap should never cause a fetch to a different, untrusted host).

    Falls back to the site's plain /sitemap.xml (ranked by
    DOCUMENT_SITEMAP_HINTS via fetch_sitemap_urls's priority_hints) when
    robots.txt declares no document-flavored Sitemap: line at all --
    confirmed live on the 2026-09-14 Phase 3 sample: 9 of 10 spot-checked
    OEM sites with a normal, crawlable product sitemap had *no* Sitemap:
    line in robots.txt whatsoever (not even a document-flavored one to
    reject), so the robots.txt-only path found zero documents regardless
    of whether the site actually published any. (The hint filter itself
    can also reject a real, working document-flavored declaration whose
    own path doesn't happen to contain one of DOCUMENT_SITEMAP_HINTS --
    not yet observed live, but the same fallback covers that shape too,
    at the cost of one extra fetch only when the robots.txt path already
    found nothing.) This fallback returns raw sitemap URLs unfiltered by
    content type -- safe because the caller (crawl_and_cache_oem_documents)
    runs every URL through
    classify_document, which already rejects anything that isn't a real
    document by its own filename/path; a non-document URL here costs one
    cheap in-memory classification attempt, no extra network fetch.
    Returns a deduplicated list of document URLs, capped at max_urls. Never
    raises.
    """
    getter = session or requests
    base_host = domain.lower().removeprefix("www.")
    urls = []
    seen = set()
    for sitemap_url in fetch_robots_sitemaps(domain, session=session):
        if urlparse(sitemap_url).netloc.lower().removeprefix("www.") != base_host:
            continue
        try:
            resp = getter.get(sitemap_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException:
            continue
        if resp.status_code != 200 or _response_too_large(resp):
            continue
        root = _parse_xml_safely(resp.content)
        if root is None:
            continue

        tag = etree.QName(root.tag).localname
        if tag == "urlset":
            if _add_locs(_extract_locs(root), urls, seen, max_urls):
                return urls
            continue
        if tag != "sitemapindex":
            continue

        for sub_url in _extract_locs(root)[:MAX_SITEMAP_INDEX_FANOUT]:
            if urlparse(sub_url).netloc.lower().removeprefix("www.") != base_host:
                continue
            try:
                sub_resp = getter.get(sub_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            except requests.RequestException:
                continue
            if sub_resp.status_code != 200 or _response_too_large(sub_resp):
                continue
            sub_root = _parse_xml_safely(sub_resp.content)
            if sub_root is None:
                continue
            if _add_locs(_extract_locs(sub_root), urls, seen, max_urls):
                return urls

    if urls:
        return urls

    return fetch_sitemap_urls(domain, session=session, max_urls=max_urls,
                               priority_hints=DOCUMENT_SITEMAP_HINTS)


def _filename_from_url(url):
    name = urlparse(url).path.rsplit("/", 1)[-1]
    return unquote(name) or None


def crawl_and_cache_oem_documents(conn, oem_id, domain, session=None,
                                   max_urls=MAX_DOCUMENT_URLS, dry_run=False):
    """
    Discover this OEM's document-sitemap URLs, classify each one via
    classify_document (filename/URL keywords only -- no per-URL page fetch,
    unlike crawl_and_cache_oem_catalog's product-page crawl, since a
    document sitemap URL's own filename is the only signal available before
    ever touching the linked PDF/file itself), and cache every classified
    URL in oem_catalog_cache (source_type='document'). A URL
    classify_document can't categorize (returns None) is skipped -- never
    cached as "Other", per the design doc's resolved open question 3. Never
    raises on a single URL's classification; returns the number of
    documents cached.

    max_urls caps how many document-sitemap URLs are *examined* (passed
    straight through to fetch_document_sitemap_urls), not how many are
    cached -- most examined URLs won't classify at all, so the number
    actually written to oem_catalog_cache is typically well below max_urls.

    dry_run=True still performs every fetch (robots.txt + each document
    sitemap) so a dry-run backfill exercises real crawl behavior, but skips
    the upsert_oem_catalog_document write -- same convention as
    crawl_and_cache_oem_catalog's dry_run.
    """
    urls = fetch_document_sitemap_urls(domain, session=session, max_urls=max_urls)
    cached = 0
    for url in urls:
        filename = _filename_from_url(url)
        result = classify_document(url=url, title=filename)
        if result is None:
            continue
        category, _method, _reasons = result
        if not dry_run:
            images_db.upsert_oem_catalog_document(conn, oem_id, url, filename, category)
        cached += 1
    return cached
