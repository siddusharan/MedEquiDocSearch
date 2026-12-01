"""
Tier A crawl-once corpus: bulk-dump every distributor's catalog via
Shopify's `/products.json` endpoint instead of querying `/search/
suggest.json` once per device. Turns O(devices) live network calls into
O(stores) crawls, cached in catalog.oem_catalog_cache (source_type=
'distributor'), matched offline.

Verified live (2026-07-22):
  - `/products.json?limit=250&page=N` serves up to page 100 -- a **hard
    cap of exactly 25,000 products per store**, regardless of the store's
    true size (some stores carry far more; see sitemap counts in
    docs/SCALING_PLAN.md). This module is the cheap "hybrid" pass; the
    sitemap+per-product-fetch deep crawl that fills in everything past the
    cap is now built -- see fetch_sitemap_handles / compute_missing_handles
    / fetch_product_by_handle here, driven by
    cost/scripts/deep_crawl_distributors.py.
  - The 429 rate limit is **global per-IP, not per-domain**: three
    different stores returned HTTP 429 with identical bodies at the same
    moment. So pacing must be a single shared Throttle across every
    domain, not one per domain.

Each product's *first* variant is used as the representative price/sku,
matching the convention common.discovery.distributors._first_variant_sku
already uses for the live per-device search path -- so a device that
would score against a store's live search result scores the same way
against this cached copy.
"""
import re
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

import requests

from .. import config
from ..throttle import Throttle
from .distributors import DISTRIBUTORS

HEADERS = {**config.SHARED_HTTP_HEADERS, "Accept": "application/json,text/plain,*/*"}
REQUEST_TIMEOUT = 25
PAGE_SIZE = 250
MAX_PAGES = 100  # the endpoint 400s past this regardless of store size
MIN_INTERVAL = 0.6  # global pacing; empirically avoided 429s in short bursts
# A real crawl run observed the 429 window lasting several minutes for
# some stores (recovered on its own partway through a 31-store sequential
# crawl) -- a short backoff budget gives up mid-block and returns [],
# which crawl_store cannot distinguish from "genuinely reached the end of
# this store's catalog". Better to wait it out; this is a one-time crawl,
# so total wall-clock time matters far less than not silently recording
# a real store as empty.
MAX_BACKOFF = 60.0
MAX_RETRY_ATTEMPTS = 10
SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
# Reject a sitemap index/shard response larger than this before parsing it.
# Production shards run ~500KB per 1,000 URLs, so this is a generous ceiling
# on an unattended multi-day run, not a tight one.
MAX_SITEMAP_RESPONSE_BYTES = 10_000_000

_throttle = Throttle(MIN_INTERVAL)


class StillRateLimited(Exception):
    """Raised when a page is still 429ing after MAX_RETRY_ATTEMPTS -- distinct
    from a genuine empty/short page, which means "end of this store's
    catalog". Conflating the two would silently record a real store as
    having zero products."""


def _to_float_price(raw):
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return val


def _first_variant(product):
    variants = product.get("variants") or []
    if variants and isinstance(variants[0], dict):
        return variants[0]
    return {}


def _product_image_url(product):
    """
    /products.json's image shape (verified live, 2026-07-22, medute.com):
    an `images` list of dicts keyed `src`, the first entry being the
    product's primary photo. A top-level singular `image` dict (also keyed
    `src`) is a fallback some stores populate instead of/in addition to
    the list. Different shape from common.discovery.distributors's
    suggest.json endpoint (`featured_image`/bare-string `image`) -- a
    different Shopify endpoint, not reused directly.
    """
    images = product.get("images")
    if isinstance(images, list) and images:
        first = images[0]
        if isinstance(first, dict) and first.get("src"):
            return first["src"]
    image = product.get("image")
    if isinstance(image, dict) and image.get("src"):
        return image["src"]
    return None


def _product_row(domain, product):
    variant = _first_variant(product)
    price = _to_float_price(variant.get("price"))
    if price is None:
        return None
    handle = product.get("handle") or ""
    url = f"https://{domain}/products/{handle}" if handle else None
    if not url:
        return None
    return {
        "url": url,
        "title": (product.get("title") or "").strip(),
        "vendor": (product.get("vendor") or "").strip(),
        "sku": (variant.get("sku") or "").strip(),
        "price": price,
        "source_domain": domain,
        "image_url": _product_image_url(product),
    }


def _sitemap_shard_urls(index_xml):
    """
    Parse a Shopify sitemap.xml index into its sitemap_products_*.xml shard
    URLs -- ignores non-product shards (agentic_discovery, collections,
    pages). ElementTree already unescapes &amp; in attribute/text content,
    so returned URLs have plain & in their query strings.
    """
    root = ET.fromstring(index_xml)
    urls = []
    for sitemap in root.findall(f"{SITEMAP_NS}sitemap"):
        loc = sitemap.findtext(f"{SITEMAP_NS}loc")
        if loc and "/sitemap_products_" in loc:
            urls.append(loc)
    return urls


def _handles_from_shard(shard_xml):
    """
    Extract product handles from a sitemap_products_*.xml shard's <loc>
    entries. Only /products/<handle> paths count -- the first shard also
    lists the bare homepage URL, which this skips since it has no
    /products/ segment.
    """
    root = ET.fromstring(shard_xml)
    handles = []
    for url_el in root.findall(f"{SITEMAP_NS}url"):
        loc = url_el.findtext(f"{SITEMAP_NS}loc")
        if not loc:
            continue
        match = re.search(r"/products/([^/?#]+)", loc)
        if match:
            handles.append(match.group(1))
    return handles


def _bare_host(value):
    """Lowercased host with any leading `www.` stripped -- so a shard URL's
    netloc and a bare configured domain compare on the same footing."""
    return value.lower().removeprefix("www.")


def _response_too_large(resp):
    """True if this response is over MAX_SITEMAP_RESPONSE_BYTES. Checks the
    advertised content-length first (cheap), then the actual byte count --
    a lying/absent header must not be the only thing standing between an
    unattended run and an unbounded parse."""
    content_length = resp.headers.get("content-length")
    if content_length and str(content_length).isdigit() and int(content_length) > MAX_SITEMAP_RESPONSE_BYTES:
        return True
    return len(resp.content) > MAX_SITEMAP_RESPONSE_BYTES


def fetch_sitemap_handles(domain, session=None):
    """
    Full set of product handles for a store, discovered via its
    sitemap.xml -- unlike /products.json this has no page cap, so it's
    used to find what the bulk crawl (fetch_products_page/crawl_store)
    missed. `requests` follows the 301 to a www.-canonical host
    automatically (allow_redirects defaults True), so no special handling
    is needed for that. Returns an empty set if the store has no
    sitemap.xml, it's unparseable, oversized, or every shard fails -- one
    dead store must not sink a deep-crawl run across many stores.

    Two hardening rules apply to this third-party, unattended input:
      - **Same-host shards only.** A sitemap *index* is attacker-influenced
        content: a distributor's index could list a <loc> pointing at an
        arbitrary internal or external host, and fetching it would make
        this an SSRF gadget. Off-host shard URLs are skipped, never
        fetched (same rule as
        images_documents.discovery.oem_catalog_crawl.fetch_sitemap_urls).
      - **Size cap before parsing.** An enormous (hostile or merely broken)
        response would otherwise be parsed into memory in full on a run
        that lasts days.

    Deliberately scoped narrowly: this keeps stdlib ElementTree rather than
    switching parsers. ET does *not* resolve external entities by default
    (unlike lxml/minidom without explicit hardening), so classic XXE is not
    the exposure here -- the concrete risks are the SSRF-style off-host
    fetch and the unbounded-response DoS, which is exactly what the two
    rules above close. A parser swap / consolidation with
    oem_catalog_crawl.py is a separate future task, not part of this.
    """
    session = session or requests
    base_host = _bare_host(domain)
    _throttle.wait()
    try:
        resp = session.get(f"https://{domain}/sitemap.xml", headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return set()
    if resp.status_code != 200:
        return set()
    if _response_too_large(resp):
        return set()
    try:
        shard_urls = _sitemap_shard_urls(resp.text)
    except ET.ParseError:
        return set()

    handles = set()
    for shard_url in shard_urls:
        if _bare_host(urlparse(shard_url).netloc) != base_host:
            continue
        _throttle.wait()
        try:
            shard_resp = session.get(shard_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException:
            continue
        if shard_resp.status_code != 200:
            continue
        if _response_too_large(shard_resp):
            continue
        try:
            handles.update(_handles_from_shard(shard_resp.text))
        except ET.ParseError:
            continue
    return handles


def handle_from_url(url):
    """
    Inverse of the URL _product_row builds (f"https://{domain}/products/{handle}")
    -- extracts just the handle, so a cached URL and a sitemap-discovered
    handle can be compared on the same footing.
    """
    return url.rsplit("/products/", 1)[-1]


def compute_missing_handles(sitemap_handles, cached_urls):
    """
    Product handles the sitemap knows about that aren't cached yet --
    what the deep-crawl still needs to fetch for one store. Stores the
    bulk crawl (fetch_products_page) already covered in full return an
    empty set here, which is what lets the deep-crawl generalize to any
    store without a maintained "which stores are capped" list.
    """
    cached_handles = {handle_from_url(u) for u in cached_urls}
    return sitemap_handles - cached_handles


def _get_json_with_retry(url, params, session):
    """
    Paced GET with 429 backoff/retry -- shared by the bulk /products.json
    crawl (fetch_products_page) and the per-product deep-crawl fallback
    (fetch_product_by_handle). Returns the parsed JSON body's top-level
    dict, or None on a non-200/non-JSON response or a request exception
    (one dead store or one bad request must not sink a whole crawl).
    Raises StillRateLimited if still 429ing after MAX_RETRY_ATTEMPTS -- the
    caller must not treat that the same as a genuine empty/missing result.
    """
    backoff = MIN_INTERVAL
    for _attempt in range(MAX_RETRY_ATTEMPTS):
        _throttle.wait()
        try:
            resp = session.get(url, params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException:
            return None
        if resp.status_code == 429:
            backoff = min(backoff * 2, MAX_BACKOFF)
            import time
            time.sleep(backoff)
            continue
        if resp.status_code != 200 or "json" not in resp.headers.get("content-type", ""):
            return None
        try:
            return resp.json()
        except ValueError:
            return None
    raise StillRateLimited(f"{url} params={params}: still 429 after {MAX_RETRY_ATTEMPTS} attempts")


def fetch_products_page(domain, page, session=None):
    """
    One paced GET of a single /products.json page. Returns the raw
    `products` list (possibly empty -- a non-429 response with fewer than
    PAGE_SIZE products genuinely means "end of this store's catalog").
    Returns [] on a non-JSON/non-200 response or a request exception.
    Raises StillRateLimited if still 429ing after MAX_RETRY_ATTEMPTS -- the
    caller must not treat that the same as a genuine empty page.
    """
    session = session or requests
    body = _get_json_with_retry(
        f"https://{domain}/products.json", {"limit": PAGE_SIZE, "page": page}, session,
    )
    return (body or {}).get("products", [])


def fetch_product_by_handle(domain, handle, session=None):
    """
    Fetch one product via Shopify's per-product JSON endpoint -- unlike
    /products.json this isn't page-capped, so it's the deep-crawl fallback
    for stores whose bulk dump was truncated at 25,000 (see
    docs/superpowers/specs/2026-07-28-distributor-deep-crawl-design.md).
    Returns a row dict (see _product_row) or None if the product 404s
    (delisted since the sitemap snapshot was taken) or the response is
    otherwise unusable.
    """
    session = session or requests
    body = _get_json_with_retry(f"https://{domain}/products/{handle}.json", None, session)
    product = (body or {}).get("product")
    if not product:
        return None
    return _product_row(domain, product)


def crawl_store(domain, max_pages=MAX_PAGES, session=None):
    """
    Walk one store's full /products.json (capped at max_pages), yielding
    normalized product rows (see _product_row). Stops early on a
    short/empty page -- that's the end of the store's catalog. If still
    rate-limited after exhausting retries, stops and re-raises
    StillRateLimited so the caller can tell "incomplete, retry me later"
    apart from "this store's catalog is genuinely this size".
    """
    session = session or requests
    page = 1
    while page <= max_pages:
        products = fetch_products_page(domain, page, session=session)
        for p in products:
            row = _product_row(domain, p)
            if row:
                yield row
        if len(products) < PAGE_SIZE:
            return
        page += 1


def crawl_all_stores(stores=None, max_pages=MAX_PAGES, on_store_done=None):
    """
    Sequential (globally paced, not per-store parallel -- the 429 is
    IP-wide, so concurrency here would just burn through the same shared
    budget faster and trip the limit sooner) crawl of every distributor's
    /products.json. Yields (domain, row) pairs as they're found so a
    caller can upsert incrementally rather than holding the whole corpus
    in memory. Calls on_store_done(domain, row_count, incomplete) after
    each store, if given, for progress reporting -- incomplete=True means
    the store hit StillRateLimited and stopped early (needs a re-crawl),
    not that its catalog is genuinely this size.
    """
    stores = stores or DISTRIBUTORS
    session = requests.Session()
    for domain in stores:
        count = 0
        incomplete = False
        try:
            for row in crawl_store(domain, max_pages=max_pages, session=session):
                count += 1
                yield domain, row
        except StillRateLimited:
            incomplete = True
        if on_store_done:
            on_store_done(domain, count, incomplete)
