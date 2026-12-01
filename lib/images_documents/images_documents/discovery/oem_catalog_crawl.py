"""
Tier C crawl-once (Approach B, see ../../README.md "Why it's built this
way", Tier C). For each OEM, discover every
catalog/product page on its site *once*, via sitemap.xml, and cache the
result in catalog.oem_catalog_cache -- matching against the cache happens
separately (two-stage: SQL trigram pre-filter, then score_match on the
shortlist), not here.

sitemap.xml is the first genuinely new *XML* input class this codebase has
parsed (existing crawls use BeautifulSoup+lxml's HTML parser, a different
code path with different defaults and no XXE protection built in). Every
parse is XXE-safe (external entities and DTD loading disabled) and every
fetch is size-capped before parsing, since a hostile or just enormous
sitemap.xml on an unattended, 11.7K-OEM-wide backfill is a real
resource-exhaustion risk, not a hypothetical one. Never raises -- same
convention as every other discovery function in this codebase (a failed
fetch/parse means "no URLs from this OEM's sitemap," not a crashed batch.
"""
import gzip
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from lxml import etree

from common import config

from .. import db as images_db
from ..extraction.photo import _from_common_selectors, _from_jsonld, _from_meta
from .oem_photo_sites import CATALOG_PATHS, _discover_catalog_links

HEADERS = {**config.SHARED_HTTP_HEADERS, "Accept": "application/xml,text/xml,*/*;q=0.8"}
PAGE_HEADERS = {**config.SHARED_HTTP_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
REQUEST_TIMEOUT = 8
PAGE_TIMEOUT = 5
MAX_RESPONSE_BYTES = 5_000_000  # reject a sitemap response bigger than this, before parsing
MAX_SITEMAP_URLS = 500  # cap how many page URLs a single OEM's sitemap crawl returns
MAX_SITEMAP_INDEX_FANOUT = 20  # cap how many sub-sitemaps a sitemapindex crawl follows
DEFAULT_MAX_PAGES = 30  # per-OEM page budget for crawl_and_cache_oem_catalog


def _safe_xml_parser():
    """XXE-safe lxml parser: external entity resolution and DTD network
    loading are both disabled, so a malicious <!ENTITY ... SYSTEM "..."> in
    untrusted third-party sitemap.xml can never be resolved."""
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _maybe_gunzip(content):
    """Transparently decompress gzip-magic-prefixed content, else return it
    unchanged. Real sitemapindex sub-sitemaps are routinely served
    pre-gzipped as static .xml.gz files with no Content-Encoding header to
    signal it (confirmed live: all 37 of carestream.com's sub-sitemaps are
    .xml.gz) -- without this, every one of those silently fails XML parsing
    and is skipped, indistinguishable from a real 404/malformed response.
    Returns None (same "give up" signal as a parse failure) if the gzip
    magic bytes are present but decompression fails, or if the decompressed
    size exceeds MAX_RESPONSE_BYTES (a gzip-bomb guard -- the compressed-size
    check above happens before this ever runs, but decompression can still
    expand far past it). Never raises."""
    if content[:2] != b"\x1f\x8b":
        return content
    try:
        decompressed = gzip.decompress(content)
    except OSError:
        return None
    if len(decompressed) > MAX_RESPONSE_BYTES:
        return None
    return decompressed


def _parse_xml_safely(content):
    """Bytes -> lxml root element, or None on any malformed/oversized/XXE/
    undecompressible input. Never raises."""
    if len(content) > MAX_RESPONSE_BYTES:
        return None
    content = _maybe_gunzip(content)
    if content is None:
        return None
    try:
        return etree.fromstring(content, parser=_safe_xml_parser())
    except etree.XMLSyntaxError:
        return None


def _response_too_large(resp):
    content_length = resp.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_RESPONSE_BYTES:
        return True
    return len(resp.content) > MAX_RESPONSE_BYTES


def _extract_locs(root):
    """
    Every <loc> element's text, in document order. Filters to
    `isinstance(el.tag, str)` first -- with resolve_entities=False, an
    unresolved entity reference (e.g. a malicious <!ENTITY ... SYSTEM
    "..."> payload) surfaces as an lxml node whose .tag is a callable, not
    a string; passing that to etree.QName() raises. Skipping it here means
    the entity is never resolved to anything (safe) and never crashes the
    parse (never-raise convention), rather than silently succeeding on the
    happy path and only breaking on the exact input this function exists
    to defend against.
    """
    return [
        el.text.strip()
        for el in root.iter()
        if isinstance(el.tag, str) and etree.QName(el.tag).localname == "loc"
        and el.text and el.text.strip()
    ]


def _rank_by_hints(urls, hints):
    """
    Stable-sort `urls` so any whose path contains one of `hints` (case-
    insensitive substring) comes first, preserving relative order within
    each group. Without this, fetch_sitemap_urls's max_urls truncation
    keeps whatever happened to appear first in the sitemap XML's raw
    document order -- confirmed live on zirkonzahn.com: its real
    download-section pages sit at position 704 of a 4,228-URL sitemap, so
    a plain [:max_urls] slice never reaches them regardless of budget.
    Ranking first means truncation drops low-relevance URLs, not
    high-relevance ones that simply appeared later in the file.
    """
    if not hints:
        return urls

    def _rank(url):
        path = urlparse(url).path.lower()
        return 0 if any(h in path for h in hints) else 1

    return sorted(urls, key=_rank)


def fetch_sitemap_urls(domain, session=None, max_urls=MAX_SITEMAP_URLS, priority_hints=None):
    """
    Fetch and parse `domain`'s sitemap.xml. Returns a list of page URLs
    (capped at max_urls), or [] on any failure -- 404, network error,
    malformed/truncated XML, an oversized response, or an XXE-attempt
    payload. Handles both sitemap shapes: a plain <urlset> of pages, and a
    <sitemapindex> of other sitemaps (one level of nesting, same-host sub-
    sitemaps only -- an index entry pointing off-host is never fetched).

    priority_hints, when given, ranks every discovered URL via
    _rank_by_hints before the max_urls cap is applied -- the sitemapindex
    branch collects every sub-sitemap up to MAX_SITEMAP_INDEX_FANOUT
    before ranking+truncating (rather than stopping as soon as max_urls
    raw entries accumulate) specifically so ranking has the full candidate
    pool to work with, not just whichever sub-sitemaps were fetched first.
    Default (None) preserves the original raw-document-order behavior the
    photo pipeline's Tier C already depends on.

    Retries once at `www.{domain}` if the bare domain returns nothing --
    confirmed live: arthrex-cleveland.com's bare apex 404s on /sitemap.xml
    specifically (a WordPress redirect-to-www rule that doesn't cover every
    path) while www.arthrex-cleveland.com/sitemap.xml resolves (via a
    further redirect) to a real sitemap. Only fires when the first attempt
    already returned [] and `domain` isn't already www.-prefixed, so it can
    only recover previously-lost cases, never change one that already
    worked.
    """
    if not domain.lower().startswith("www."):
        urls = _fetch_sitemap_urls_at(domain, session=session, max_urls=max_urls,
                                       priority_hints=priority_hints)
        if urls:
            return urls
        return _fetch_sitemap_urls_at(f"www.{domain}", session=session, max_urls=max_urls,
                                       priority_hints=priority_hints)
    return _fetch_sitemap_urls_at(domain, session=session, max_urls=max_urls,
                                   priority_hints=priority_hints)


def _fetch_sitemap_urls_at(domain, session=None, max_urls=MAX_SITEMAP_URLS, priority_hints=None):
    """Single-attempt worker for fetch_sitemap_urls -- no www retry of its
    own, so the retry wrapper can call it twice without double-retrying."""
    getter = session or requests
    url = f"https://{domain}/sitemap.xml"
    try:
        resp = getter.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    if _response_too_large(resp):
        return []

    root = _parse_xml_safely(resp.content)
    if root is None:
        return []

    tag = etree.QName(root.tag).localname
    if tag == "urlset":
        locs = _extract_locs(root)
        return _rank_by_hints(locs, priority_hints)[:max_urls]

    if tag != "sitemapindex":
        return []

    base_host = domain.lower().removeprefix("www.")
    urls = []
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
        urls.extend(_extract_locs(sub_root))
        if not priority_hints and len(urls) >= max_urls:
            break
    return _rank_by_hints(urls, priority_hints)[:max_urls]


def _looks_like_product_page(url, soup):
    """
    Precision gate for og:image/twitter:image/CSS-selector-sourced images
    only -- schema.org Product-typed JSON-LD (_from_jsonld) already
    verifies @type itself and bypasses this entirely. Needed because
    sitemap.xml lists *every* page on a site -- blog posts, corporate/
    leadership pages, the homepage -- almost all of which carry an
    og:image for social-share previews despite having nothing to do with
    any device (real false positives found via live measurement: Brainlab's
    "Beyond the Lab" blog post, Applied Medical's "Corporate Social
    Responsibility" page, and bare OEM homepages all got cached with an
    image and later scored as a plausible device match purely on shared
    brand-name text). Two independent signals, either is enough:
    og:type=product (an explicit e-commerce marker), or a CATALOG_PATHS-
    style URL (the same fixed-path list oem_photo_sites.py already treats
    as "this is a catalog area of the site").
    """
    og_type = soup.find("meta", attrs={"property": "og:type"})
    if og_type and (og_type.get("content") or "").strip().lower() == "product":
        return True
    path = urlparse(url).path.lower()
    return any(hint in path for hint in CATALOG_PATHS)


def _fetch_title_and_image(url, session=None):
    """
    Fetch `url` once; return (title, image_url), either possibly None on a
    partial or total miss. Reuses extraction.photo's jsonld/og:image/
    selector extractors (imported directly rather than duplicated), and
    additionally reads the page's own <title> tag -- this crawl-once step
    needs both fields per page in a single request, unlike Tier B's
    extract_image caller, which only ever needed the image.
    Deriving title from the fetched page itself (not from sitemap.xml,
    which carries no anchor/title text at all) keeps this field uniformly
    populated regardless of which discovery path found the URL -- resolves
    the Eng review's "sitemap URLs vs CATALOG_PATHS-crawled links carry
    different text" finding by making the primary match signal (title)
    never depend on which path found the page.

    Unlike Tier B's extract_image (a jsonld -> og:image -> selector
    cascade with no further gating), an og:image/selector-sourced image
    here is only kept when _looks_like_product_page confirms this is
    actually a product page -- see that function's docstring for why.
    Tier B doesn't need this gate: a web-search result there already
    narrowed candidates to something query-relevant, whereas this crawl
    walks an OEM's *entire* sitemap indiscriminately.

    Never raises; (None, None) on any fetch/parse failure, matching every
    other discovery function in this codebase.
    """
    getter = session or requests
    try:
        resp = getter.get(url, headers=PAGE_HEADERS, timeout=PAGE_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return None, None
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
        return None, None
    soup = BeautifulSoup(resp.text, "lxml")
    image_url = _from_jsonld(soup)
    if not image_url and _looks_like_product_page(url, soup):
        image_url = _from_meta(soup) or _from_common_selectors(soup)
    title_el = soup.find("title")
    title = title_el.get_text(strip=True) if title_el else None
    return title, image_url


def _discover_catalog_path_links(domain, session=None, limit=DEFAULT_MAX_PAGES, extra_paths=()):
    """
    Fallback discovery when sitemap.xml is absent/empty: the existing
    fixed-path guess-and-crawl (same CATALOG_PATHS + _discover_catalog_links
    Tier C already uses for a single device, reused here for the whole-site
    crawl-once step rather than duplicated). Returns [(url, link_text)].
    Never raises -- a single path's fetch failure is skipped, not fatal.

    extra_paths appends additional fixed paths to probe alongside
    CATALOG_PATHS, walked in the same loop -- default () preserves the
    original CATALOG_PATHS-only behavior byte-identical for every existing
    caller (the photo pipeline's Tier C). Added for the document coverage
    pipeline (see document_coverage_pipeline.DOCUMENT_HUB_FALLBACK_PATHS):
    CATALOG_PATHS is a product/shop vocabulary built for photo discovery
    and confirmed live to find nothing on sites whose real content lives
    under /support, /resources, /downloads -- a document-oriented caller
    needs its own vocabulary probed too, not a replacement for the
    product-page one (a site can have both a shop and a support section).
    """
    getter = session or requests
    links = []
    for path in tuple(CATALOG_PATHS) + tuple(extra_paths):
        if len(links) >= limit:
            break
        url = f"https://{domain}{path}"
        try:
            resp = getter.get(url, headers=PAGE_HEADERS, timeout=PAGE_TIMEOUT, allow_redirects=True)
        except requests.RequestException:
            continue
        if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        for link_text, link_url in _discover_catalog_links(soup, resp.url, limit=limit - len(links)):
            links.append((link_url, link_text))
            if len(links) >= limit:
                break
    return links


def crawl_and_cache_oem_catalog(conn, oem_id, domain, session=None, max_pages=DEFAULT_MAX_PAGES,
                                 dry_run=False, priority_hints=None, extra_paths=()):
    """
    Crawl-once (Approach B): discover up to max_pages catalog/product pages
    on `domain` -- sitemap.xml first, falling back to the existing
    CATALOG_PATHS guess-and-crawl only when the sitemap is absent/empty --
    and cache each page's title/link_text/image_url in oem_catalog_cache.
    A page with neither a title nor an image is skipped (nothing useful to
    cache). Never raises on a single page's failure; returns the number of
    pages actually cached.

    priority_hints is passed straight through to fetch_sitemap_urls (see
    its docstring) -- lets a document-oriented caller rank sitemap URLs by
    a different vocabulary (download/resource/manual/...) than the
    default photo/product-page crawl uses, without changing that default.
    Only affects the sitemap path; the CATALOG_PATHS fallback is
    unaffected since it has no sitemap document order to re-rank.

    extra_paths is passed straight through to _discover_catalog_path_links
    (see its docstring) -- only affects the no-sitemap fallback, same
    "additive, default-preserving" shape as priority_hints above.

    dry_run=True still performs every fetch (sitemap + per-page HTTP/parse)
    so a dry-run backfill exercises real crawl behavior, but skips the
    upsert_oem_catalog_page write -- same "discovery always runs, only the
    write is gated" convention as photo_pipeline.process_device's dry_run.
    """
    sitemap_urls = fetch_sitemap_urls(domain, session=session, max_urls=max_pages,
                                       priority_hints=priority_hints)
    if sitemap_urls:
        pages = [(url, None) for url in sitemap_urls[:max_pages]]
    else:
        pages = _discover_catalog_path_links(domain, session=session, limit=max_pages,
                                              extra_paths=extra_paths)

    cached = 0
    for url, link_text in pages:
        title, image_url = _fetch_title_and_image(url, session=session)
        if not title and not image_url:
            continue
        if not dry_run:
            images_db.upsert_oem_catalog_page(conn, oem_id, url, title, link_text, image_url)
        cached += 1
    return cached
