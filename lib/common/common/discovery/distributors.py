"""
Tier A discovery: distributor on-site product search.

WHY NOT A SEARCH ENGINE:
Every search-engine backend we tried (DuckDuckGo html/ endpoint, DDG lite/,
Bing via headless Chromium) throttles or CAPTCHAs scripted traffic within
1-2 queries -- they are built to stop exactly this (see cost/archive/). So
instead of *searching the web* for each device, we query the on-site
product-search endpoints of medical-supply distributors directly.

Almost all of these distributors run on Shopify, which exposes a public
JSON search endpoint at `/search/suggest.json` (and a full catalog dump at
`/products.json`). These endpoints exist to serve the store's own frontend
autocomplete, so they return clean JSON, are not CAPTCHA-protected, and
tolerate rapid scripted access (verified: 25 rapid queries to one store, 0
throttled). Each store only carries a slice of the market, so we fan every
query out across a pool of stores and let the matching module pick the
best hit.

This module does discovery + normalization only. Scoring and DB writes
live in each tool's own matching/db modules (cost.matching.scoring,
cost.db / images_documents.db).

Two real consumers today: cost/ (price matching) and images_documents/
Phase 1 (device photos -- Shopify's suggest.json product objects already
carry an image reference, extracted below into `image_url` alongside the
price/title/vendor/sku fields cost/ uses; price scraping simply ignores
the extra field).
"""
import threading

import requests

from .. import config
from ..throttle import Throttle

# Shopify medical/dental/lab distributors verified to serve
# /search/suggest.json (probed live before writing this). The pool is
# deliberately broad-catalog general distributors so that between them they
# cover many OEM brands. Add more domains here to widen coverage -- any
# Shopify store works with zero other changes.
DISTRIBUTORS = [
    "saveritemedical.com",
    "medute.com",
    "graylinemedical.com",
    "us.pristine-medical.com",
    "tigermedical.com",
    "medicalsupplypros.com",
    "expressmed.com",
    "tricaredme.com",
    "medicalwholesaleoutlet.com",
    "discountmedicalsupplies.com",
    "mountainside-medical.com",
    # Added to widen category coverage beyond general medical wholesale --
    # each individually verified live to serve /search/suggest.json with
    # real product results (2026-07-20).
    "athomemedical.com",         # urology/catheter supplies
    "joinbetter.com",            # diabetes/ostomy/urology/incontinence
    "shop-orthopedics.com",      # orthopedic braces/supports
    "orthout.com",               # orthopedic braces/supports
    "tensnet.com",               # PT/rehab, braces
    "powersystems.com",          # PT/rehab equipment
    "american-hospitalsupply.com",  # general medical/rehab
    # Added to target the categories images_documents' real batch data
    # showed had the lowest hit rates (dental fabrication/implants,
    # orthopaedic screws/plates/implants) -- each individually verified
    # live to serve /search/suggest.json with real product results across
    # multiple query terms, same rigor as the batch above (2026-07-22).
    "dentalmarketplace.com",     # dental supplies, general
    "gdt-implants.com",          # dental implants specifically
    "eagle-dental-burs.com",     # dental implants/burs
    "wholedent.com",             # dental supplies/lab
    "bracedirect.com",           # orthopedic braces
    "riomedicalus.com",          # orthopedic braces/supports
    "rcai.com",                  # orthopaedic trauma implants/surgical
    "concord-surgical.com",      # veterinary surgical/orthopaedic implants
    "kvpvet.com",                # veterinary surgical supplies
    "medicalsupplygroup.com",    # orthopedic + general surgical instruments
    "mfimedical.com",            # general medical/surgical equipment
    "onlinemedicalsupply.com",   # general medical/surgical, wound care
    "pedifix.com",               # podiatry
    # Added widening general medical/DME coverage -- verified live to serve
    # /search/suggest.json and /products.json with real product results
    # (2026-07-23).
    "buymedical.com",            # general home medical/DME (incontinence, nutrition, wound care)
]

HEADERS = {**config.SHARED_HTTP_HEADERS, "Accept": "application/json,text/plain,*/*"}
REQUEST_TIMEOUT = 10
SUGGEST_LIMIT = 6  # products to pull per store per query

# Minimum seconds between two requests to the SAME store domain -- same safe
# pacing already proven for Startpage (discovery/web.py's 2.5s throttle).
# Real incident, 2026-07-23: search_one_store had no throttle at all, and
# search_distributors' per-query fan-out is fully concurrent (one request per
# store at once). Across a large batch this is fine per-query in isolation,
# but build_queries' "try the next query variant" loop only breaks early on a
# non-empty result -- once nothing is ever found (as happened here), every
# device retries ALL query variants against ALL stores, multiplying the
# request rate per store far beyond what a single device's fan-out implies.
# A live 1000-device batch drove every one of ~30 distributor domains into a
# Cloudflare 429 "Verifying your connection" bot-challenge within ~4 minutes.
# Keyed per-domain (not one global lock) so a single device's normal fan-out
# across DIFFERENT stores is unaffected -- only repeated hits to the SAME
# store, across devices/queries over time, get paced.
STORE_MIN_INTERVAL = 2.5

_store_throttles_lock = threading.Lock()
_store_throttles = {}


def _throttle_for(domain):
    with _store_throttles_lock:
        throttle = _store_throttles.get(domain)
        if throttle is None:
            throttle = Throttle(STORE_MIN_INTERVAL)
            _store_throttles[domain] = throttle
        return throttle


def _first_variant_sku(product):
    """Shopify products carry variants; the first variant's SKU is the best
    part-number signal to feed into scoring."""
    variants = product.get("variants") or []
    if variants and isinstance(variants[0], dict):
        return variants[0].get("sku") or ""
    return ""


def _to_float_price(raw):
    """Shopify prices come as strings ('999.90') or sometimes cents ints."""
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return val


def _product_image_url(product):
    """
    Shopify suggest.json product objects carry an image reference in two
    different shapes on the same response, verified live against a real
    store (medute.com): `featured_image` is a dict keyed `url` (not `src`
    -- that's the shape a different Shopify endpoint, like /products.json,
    uses), and `image` is a bare URL *string*, not a dict at all. Check
    both shapes for both keys so this doesn't silently break again if a
    store's endpoint version differs. Absolute URL already (Shopify CDN),
    unlike `url` which is relative to the store's own domain, so no join
    is needed here.
    """
    for key in ("featured_image", "image"):
        img = product.get(key)
        if isinstance(img, str) and img:
            return img
        if isinstance(img, dict):
            src = img.get("url") or img.get("src")
            if src:
                return src
    return None


def search_one_store(domain, query, limit=SUGGEST_LIMIT):
    """
    Query a single Shopify store's suggest endpoint. Returns a list of
    normalized candidate dicts, or [] on any error/miss (never raises --
    one dead store must not sink the whole batch).
    """
    url = f"https://{domain}/search/suggest.json"
    params = {
        "q": query,
        "resources[type]": "product",
        "resources[limit]": limit,
    }
    _throttle_for(domain).wait()
    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200 or "json" not in resp.headers.get("content-type", ""):
            return []
        products = (
            resp.json()
            .get("resources", {})
            .get("results", {})
            .get("products", [])
        )
    except (requests.RequestException, ValueError):
        return []

    candidates = []
    for p in products:
        price = _to_float_price(p.get("price"))
        if price is None:
            continue
        rel_url = p.get("url", "")
        abs_url = f"https://{domain}{rel_url}" if rel_url.startswith("/") else rel_url
        candidates.append(
            {
                "title": (p.get("title") or "").strip(),
                "price": price,
                "url": abs_url.split("?")[0],  # drop shopify tracking querystring
                "vendor": (p.get("vendor") or "").strip(),
                "sku": _first_variant_sku(p),
                "domain": domain,
                "image_url": _product_image_url(p),
            }
        )
    return candidates


def search_distributors(query, stores=None, max_workers=None):
    """
    Fan `query` out across every distributor concurrently (one request per
    store), aggregate and dedupe the candidates. Deduped by product URL so
    the same listing surfaced by two stores isn't double-counted.

    max_workers defaults to one worker per store so growing DISTRIBUTORS
    doesn't silently increase per-query latency (each request is an
    independent short HTTP call to a different domain, not shared load
    against any single one).

    Returns: list[dict] candidates (see search_one_store for shape).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    stores = stores or DISTRIBUTORS
    max_workers = max_workers or len(stores)
    all_candidates = []
    seen_urls = set()

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(search_one_store, d, query): d for d in stores}
        for fut in as_completed(futures):
            for cand in fut.result():
                key = cand["url"] or (cand["domain"], cand["title"])
                if key in seen_urls:
                    continue
                seen_urls.add(key)
                all_candidates.append(cand)
    return all_candidates


if __name__ == "__main__":
    import time
    # Smoke test against a few real catalog-style queries.
    for q in [
        "V-Go Disposable Insulin Delivery",
        "Stat-A-Dyne Wrist",
        "Aerochamber Plus Flow-Vu",
        "Globe Scientific biohazard bag 4923",
    ]:
        t0 = time.time()
        cands = search_distributors(q)
        print(f"\n'{q}' -> {len(cands)} candidates in {time.time()-t0:.1f}s")
        for c in sorted(cands, key=lambda x: x["price"])[:4]:
            print(f"   ${c['price']:>9.2f}  {c['title'][:55]:55s}  [{c['domain']}] "
                  f"sku={c['sku']} image={'yes' if c['image_url'] else 'no'}")
