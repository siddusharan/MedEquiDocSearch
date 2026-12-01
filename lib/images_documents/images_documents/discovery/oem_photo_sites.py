"""
Tier C discovery: OEM-direct equipment photo lookup. Fires when Tier A
(common.discovery.distributors, Shopify) and Tier B (generic web search)
both find nothing for a device, or when they found only a low-confidence
hit worth trying to upgrade (never a medium/high-confidence hit, and never
a downgrade -- see photo_pipeline.py) -- the population dominated by
implants, capital equipment, and custom instruments that no distributor
stocks. The manufacturer's own site almost always has a product photo even
when no distributor carries the item, so once the OEM's domain is known
(resolved by common.discovery.oem_domain, the same machinery address/
already uses), this looks there directly: first a site-restricted search
(search_site_for_photo), then a shallow catalog crawl
(crawl_catalog_for_photo) if the search finds nothing.

Every candidate is passed through _has_no_real_identity_signal before
being accepted: cost.matching.scoring.score_match's flat oem_domain_match
bonus ("this page is on the right company's site") is not by itself proof
that a given image is of the right device, so a candidate with no fuzzy
name/number similarity and no exact token overlap is rejected even if it's
otherwise the OEM's own domain.

Not sharing crawl code with address/discovery/oem_sites.py::gather_oem_contact
even though both are same-host link-discovery crawls -- their stopping
conditions differ (fixed 3-field target vs. open-ended "did we find a
matching product"), so a forced shared abstraction now would be premature.
"""
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from common import config
from common.text_match import alnum_tokens
from common.discovery.web import search_web
from cost.matching.scoring import confidence_band, score_match
from cost.price_pipeline import build_queries

from ..extraction.photo import extract_image

_NAME_NUMBER_SCORE_RE = re.compile(r"name_score=(\d+) number_score=(\d+)")


def _has_no_real_identity_signal(reasons):
    """
    True if score_match's result is propped up *only* by oem_domain_match
    (or nothing at all) -- no fuzzy name/number similarity and no exact
    alphanumeric token overlap. Real case caught in production: a
    "Procedure Kit ... Compression Plate" device matched a completely
    unrelated portfolio-slide image, kept alive purely by
    score_match's flat oem_domain_match bonus. "This page is on the
    right company's website" is not the same claim as "this image is of
    the right device" -- Tier C exists specifically to trust the
    manufacturer's site *more* than a generic result, so it needs a real
    identity signal, not just the right domain.

    Deliberately does not treat a pack_size/size_word match alone as a
    real identity signal either -- a coincidental pack-size agreement
    plus oem_domain_match is exactly the same "right company, not
    necessarily the right product" shape this guard exists to catch.

    _NAME_NUMBER_SCORE_RE depends on cost.matching.scoring.score_match's
    reasons.insert(0, f"name_score=... number_score=...") line always
    running unconditionally, first, in that exact format (see
    cost/cost/matching/scoring.py) -- if that format ever changes, this
    parses to `None` and fails toward "reject" (returns True), not a
    crash, which is the safe direction for this guard but means a
    silent behavior change; check this function if that line moves.
    """
    if not reasons:
        return True
    m = _NAME_NUMBER_SCORE_RE.match(reasons[0])
    if not m:
        return True
    name_score, number_score = int(m.group(1)), int(m.group(2))
    has_exact_overlap = any(r.startswith("exact_token_overlap=") for r in reasons)
    return name_score == 0 and number_score == 0 and not has_exact_overlap


CATALOG_PATHS = (
    "/products", "/product", "/shop", "/store", "/catalog", "/catalogue",
)


def _site_restricted_queries(domain, queries):
    """Prefix each query variant with a site: operator scoping the search
    to just this domain. Pure, no network."""
    return [f"site:{domain} {q}" for q in queries]


def _discover_catalog_links(soup, base_url, limit=40):
    """
    Same-host links from an already-fetched page, restricted to the
    page's own host (same SSRF-conscious guard as
    address/discovery/oem_sites.py::_discover_contact_links). Unlike that
    function, this collects *every* same-host link up to `limit` -- there
    is no reliable keyword to pre-filter a "product page" link on, so
    filtering happens later via _best_catalog_link's fuzzy match against
    the device instead.
    """
    base_host = urlparse(base_url).netloc.lower().removeprefix("www.")
    seen, links = set(), []
    for a in soup.find_all("a", href=True):
        if len(links) >= limit:
            break
        href = a["href"]
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc.lower().removeprefix("www.") != base_host:
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        links.append((a.get_text(" ", strip=True), absolute))
    return links


def _best_catalog_link(links, model_name, model_number):
    """
    Fuzzy-match link text/URL against the device's model_name/model_number
    via exact alphanumeric token overlap -- the same identity signal
    cost.matching.scoring.score_match rewards most heavily (its
    exact_token_overlap bonus). Returns the (link_text, url) tuple with
    the most overlapping tokens, or None if nothing shares even one real
    token with the device's identity (missing is better than a wrong
    guess -- same principle as domain_matches_oem).
    """
    our_tokens = alnum_tokens(model_name) | alnum_tokens(model_number)
    if not our_tokens:
        return None
    best, best_overlap = None, 0
    for link_text, url in links:
        their_tokens = alnum_tokens(link_text) | alnum_tokens(url)
        overlap = len(our_tokens & their_tokens)
        if overlap > best_overlap:
            best, best_overlap = (link_text, url), overlap
    return best


def search_site_for_photo(domain, oem_name, model_name, model_number, device_category=None, session=None):
    """
    Tier C step 1: a site-restricted search for this device on the OEM's
    own domain, reusing the existing paced common.discovery.web.search_web
    (no new rate limiter -- same global 2.5s Startpage throttle every
    other search-based tier already goes through). Returns a dict for the
    best-scoring candidate, or None.
    """
    queries = build_queries(oem_name, model_name, model_number)
    site_queries = _site_restricted_queries(domain, queries)

    best = None
    for q in site_queries:
        results = search_web(q)
        if not results:
            continue
        for title, url in results:
            image_url, method = extract_image(url, session=session)
            if not image_url:
                continue
            result = score_match(
                oem_name=oem_name, model_name=model_name, model_number=model_number,
                candidate_title=title, candidate_url=url, device_category=device_category,
            )
            if _has_no_real_identity_signal(result["reasons"]):
                continue
            if best is None or result["score"] > best["score"]:
                best = {
                    "image_url": image_url, "method": method, "score": result["score"],
                    "band": confidence_band(result["score"]), "reasons": result["reasons"],
                    "link_text": title, "found_on_url": url,
                }
        if best:
            break
    return best


HEADERS = {**config.SHARED_HTTP_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
REQUEST_TIMEOUT = 8


def crawl_catalog_for_photo(domain, oem_name, model_name, model_number, device_category=None,
                             session=None, max_pages=5):
    """
    Tier C step 2 (fallback from search_site_for_photo): fetch a handful
    of likely catalog/product-listing paths on the OEM's own site, collect
    same-host links, fuzzy-match them against this device, and extract a
    photo from the best-matching page. Same page-budget/politeness
    convention as address/discovery/oem_sites.py::gather_oem_contact
    (max_pages cap, same-host-only link following) -- we're crawling
    someone else's site (PRODUCTION_PLAN.md section 4.1: stay polite).
    """
    getter = session or requests
    fetched = 0
    all_links = []
    for path in CATALOG_PATHS:
        if fetched >= max_pages:
            break
        url = f"https://{domain}{path}"
        fetched += 1
        try:
            resp = getter.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        except requests.RequestException:
            continue
        if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        all_links.extend(_discover_catalog_links(soup, resp.url))

    match = _best_catalog_link(all_links, model_name, model_number)
    if not match:
        return None
    link_text, product_url = match

    image_url, method = extract_image(product_url, session=session)
    if not image_url:
        return None
    result = score_match(
        oem_name=oem_name, model_name=model_name, model_number=model_number,
        candidate_title=link_text, candidate_url=product_url, device_category=device_category,
    )
    if _has_no_real_identity_signal(result["reasons"]):
        return None
    return {
        "image_url": image_url, "method": method, "score": result["score"],
        "band": confidence_band(result["score"]), "reasons": result["reasons"],
        "link_text": link_text, "found_on_url": product_url,
    }
