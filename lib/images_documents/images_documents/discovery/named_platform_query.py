"""
Standalone, DB-free query functions for the named SaaS search platforms
(Coveo, Algolia, Klevu, Swiftype/Elastic App Search) found by the
2026-09-28 durable-OEM Tier 1 platform triage
(images_documents/results/durable_oem_tier1_evidence_2026-09-28.json).

Deliberately NOT built on oem_api_profile.OemApiProfile / oem_api_search.py
/ oem_api_pipeline.py: those expect a real massrx `oem_id` and a device
catalog to drive per-device search terms and to write verified matches
back into `catalog.device_asset_staging`. The 2,147 durable-OEM rescout
batch is DUNS-keyed with no such linkage (see
docs/HOW_TO_SCOUT_NEW_OEM_WEBSITES.md and
scripts/discover_durable_oem_documents.py's own docstring for why), so
there is nothing to gate a per-device match against yet -- what's useful
right now is just "can we call this vendor's real search API and get back
real documents," independent of any device.

Each `query_*` function takes the platform's own raw credentials (already
proven live per-vendor in platform_approach/platforms/coveo.py and
algolia.py, or newly discovered here -- see
scripts/query_named_platform_oems.py's own docstring for how credentials
are found from a vendor's page HTML) and a free-text query string, and
returns a plain list of normalized `{"title": ..., "url": ..., "raw": {...}}`
dicts -- no matching, no classification, no S3 staging. Callers that do
want the full per-device Stage 1/Stage 2 treatment for a platform already
proven to have >=2 confirmed vendors should add a config entry to
platform_approach/platforms/{coveo,algolia}.py instead of using this
module -- this module is for exactly the opposite case: broad, DB-free
"does this OEM's site really have documents" queries across many
DUNS-keyed OEMs that don't have (and may never get) a massrx oem_id.

Every function makes exactly one HTTP call (plus, for Coveo, an optional
token-acquisition call) and never raises on a network/parse failure --
callers get back an empty list rather than a crash, since this is used
across many independently-flaky live vendor sites in a batch script (see
scripts/query_named_platform_oems.py). No bot-evasion of any kind is
attempted anywhere in this module: a 403/CAPTCHA/Cloudflare-challenge
response is treated as "no documents", not as a page to fight past.
"""
import json
import re

import requests

DEFAULT_TIMEOUT = 15
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
}

TOKEN_HTML_RE = re.compile(r'"token"\s*:\s*"([^"]+)"')


def _get_session(session):
    """Returns the given session, or a fresh throwaway one. Never mutates
    a caller-supplied session's headers (each call passes its own)."""
    return session or requests.Session()


# --------------------------------------------------------------------------
# Coveo -- POST {search_url} with a Bearer token, org id baked into
# search_url's own `?organizationId=...` query string (the shape confirmed
# live in profiles/philips.py, profiles/smith_nephew.py, profiles/dentsply.py,
# profiles/siemens.py and platform_approach/platforms/coveo.py).
# --------------------------------------------------------------------------

def get_coveo_search_token(token_url, method="get", body=None, from_html=False, session=None,
                            timeout=DEFAULT_TIMEOUT):
    """
    Acquires a Coveo search token the way a real vendor page does --
    GET/POST a dedicated token endpoint (`from_html=False`) or scrape it
    out of a page's inline JSON (`from_html=True`, e.g. Cepheid's
    global-support page). Returns the token string, or None on any
    failure (never raises). Some vendors (Philips) need no real token at
    all -- the literal string "none" is a valid Bearer value for them;
    callers in that position should skip this function entirely.
    """
    session = _get_session(session)
    try:
        if method == "post":
            resp = session.post(token_url, headers=DEFAULT_HEADERS, json=body or {}, timeout=timeout)
        else:
            resp = session.get(token_url, headers=DEFAULT_HEADERS, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    if from_html:
        m = TOKEN_HTML_RE.search(resp.text)
        return m.group(1) if m else None
    try:
        return resp.json().get("token")
    except ValueError:
        return None


def query_coveo_platform(search_url, query, token="none", search_hub="default", number_of_results=20,
                          extra_body=None, session=None, timeout=DEFAULT_TIMEOUT):
    """
    Runs one Coveo Headless/Search-v2 query and returns a normalized
    document list. `search_url` must already carry `?organizationId=...`
    (Coveo's org id is baked into the URL, not the body, in every vendor
    confirmed so far). `token` defaults to the literal "none" -- some
    vendors' endpoints (Philips) accept this as-is; others need a real
    token from `get_coveo_search_token()` first.

    Returns [] on any network/parse failure or non-200 response -- never
    raises. Each item: {"title": str, "url": str, "raw": <full Coveo
    result dict, for platform-specific field digging>}.
    """
    session = _get_session(session)
    body = {"q": query, "searchHub": search_hub, "numberOfResults": number_of_results}
    if extra_body:
        body.update(extra_body)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        resp = session.post(search_url, headers=headers, json=body, timeout=timeout)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
    except ValueError:
        return []
    out = []
    for r in data.get("results", []):
        out.append({"title": r.get("title"), "url": r.get("clickUri") or r.get("uri"), "raw": r})
    return out


# --------------------------------------------------------------------------
# Algolia -- POST {app_id}-dsn.algolia.net/1/indexes/{index}/query with
# X-Algolia-API-Key/X-Algolia-Application-Id headers (confirmed live in
# profiles/atos_medical.py, coopersurgical.py, sterngold.py and
# platform_approach/platforms/algolia.py).
# --------------------------------------------------------------------------

def discover_algolia_indices(app_id, api_key, session=None, timeout=DEFAULT_TIMEOUT):
    """
    Lists every index a given (app_id, api_key) pair can see, via
    `GET {app_id}.algolia.net/1/indexes`. Confirmed live 2026-09-28: a
    plain front-end *search* key (not an admin key) is enough for this
    endpoint on every vendor tried so far -- useful because a vendor's
    real index name is essentially never guessable from its domain (e.g.
    CooperSurgical's real index is "csi_searchable_posts", not
    "coopersurgical" or "wp_posts"). Returns [] on any failure.
    """
    session = _get_session(session)
    url = f"https://{app_id}.algolia.net/1/indexes"
    headers = {"X-Algolia-API-Key": api_key, "X-Algolia-Application-Id": app_id}
    try:
        resp = session.get(url, headers=headers, timeout=timeout)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        return [item["name"] for item in resp.json().get("items", [])]
    except (ValueError, KeyError):
        return []


def query_algolia_platform(app_id, api_key, index, query, hits_per_page=20, extra_query=None,
                            session=None, timeout=DEFAULT_TIMEOUT):
    """
    Runs one Algolia index query and returns the raw hit list (Algolia
    hits vary too much in shape across vendors -- direct-document index
    vs. product index needing a second product-page fetch, see
    platform_approach/platforms/algolia.py's `mode` config -- to
    normalize into a single title/url shape here without guessing wrong
    for most vendors). Returns [] on any network/parse failure or
    non-200 response.
    """
    session = _get_session(session)
    url = f"https://{app_id}-dsn.algolia.net/1/indexes/{index}/query"
    headers = {"X-Algolia-API-Key": api_key, "X-Algolia-Application-Id": app_id,
               "Content-Type": "application/json"}
    body = {"query": query, "hitsPerPage": hits_per_page, **(extra_query or {})}
    try:
        resp = session.post(url, headers=headers, json=body, timeout=timeout)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        return resp.json().get("hits", [])
    except ValueError:
        return []


# --------------------------------------------------------------------------
# Klevu -- POST {search_url}/cs/v2/search (a per-vendor "KMC" hostname,
# e.g. uscs34v2.ksearchnet.com) with the public JS API key
# ("klevu-<digits>") in the request body itself, no header auth. Confirmed
# live 2026-09-28 against ironwear.com. NOTE: every Klevu deployment found
# in this batch is a Shopify/Magento *product* search widget, not a
# document library -- KLEVU_PRODUCT records are storefront SKUs, so this
# platform is lower-value for document discovery than Coveo/Algolia
# unless a vendor's KMC also indexes a KLEVU_CMS/content record type (pass
# `record_types` to try that).
# --------------------------------------------------------------------------

def query_klevu_platform(search_url, api_key, query, record_types=("KLEVU_PRODUCT",), limit=20,
                          session=None, timeout=DEFAULT_TIMEOUT):
    """
    Runs one Klevu Smart Search (`cs/v2/search`) query. `search_url` is
    the vendor-specific KMC host's full search endpoint (e.g.
    "https://uscs34v2.ksearchnet.com/cs/v2/search"), scraped from the
    vendor's own page JS (`window.klevuSettings`/`defaultKlevuSettings`
    -- see `extract_platform_credentials()`). Returns the raw `records`
    list from the first query result, or [] on any failure.
    """
    session = _get_session(session)
    body = {
        "context": {"apiKeys": [api_key]},
        "recordQueries": [{
            "id": "q1", "typeOfRequest": "SEARCH",
            "settings": {"query": {"term": query}, "typeOfRecords": list(record_types), "limit": limit},
        }],
    }
    try:
        resp = session.post(search_url, headers={"Content-Type": "application/json"}, json=body, timeout=timeout)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
        return data["queryResults"][0].get("records", [])
    except (ValueError, KeyError, IndexError):
        return []


# --------------------------------------------------------------------------
# Swiftype / Elastic App Search -- POST search-api.swiftype.com/api/v1/
# public/engines/search.json with a single "engine_key" in the body, no
# header auth. Confirmed live 2026-09-28 against vareximaging.com.
# --------------------------------------------------------------------------

def query_swiftype_platform(engine_key, query, per_page=20, session=None, timeout=DEFAULT_TIMEOUT):
    """
    Runs one Swiftype/Elastic App Search site-search query. `engine_key`
    is the vendor's public front-end key (scraped from a
    `swiftypeParams`/`SwiftypeObject` inline script, or a
    `<script id="swiftype-js-extra">` block on WordPress installs of the
    "Swiftype Search" plugin -- see `extract_platform_credentials()`).
    Returns the flattened list of records across every document type
    Swiftype returns (`records` is a dict keyed by object_type, e.g.
    "posts", "page"), or [] on any failure.
    """
    session = _get_session(session)
    url = "https://search-api.swiftype.com/api/v1/public/engines/search.json"
    body = {"engine_key": engine_key, "q": query, "per_page": per_page}
    try:
        resp = session.post(url, headers={"Content-Type": "application/json"}, json=body, timeout=timeout)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        records = resp.json().get("records", {})
    except ValueError:
        return []
    out = []
    for object_type, items in records.items():
        for item in items:
            out.append({"object_type": object_type, **item})
    return out


# --------------------------------------------------------------------------
# Shopify's own built-in `/search/suggest.json` -- NOT one of the 63 named-
# platform rows this module was originally built for, but found live
# 2026-09-28 on ~21/100 sampled "unlabeled same-origin JSON endpoint" rows
# (see scripts/query_named_platform_oems.py's sibling triage in the
# 2026-09-28 status doc) -- common enough among the 485-row unlabeled
# bucket to be worth a generic helper here rather than 100+ bespoke
# entries. No credentials needed at all (same zero-auth shape as the
# WordPress wp/v2/media pattern platform_approach/platforms/
# wordpress_rest.py already generalizes) -- just the storefront domain.
# Returns storefront *products* (and, if `types` includes them, articles/
# pages), not PDFs directly -- a real document library on a Shopify store
# is usually one more hop away on the product page itself (same "index
# holds products, not documents" shape as platform_approach/platforms/
# algolia.py's `two_step` mode), so this is a discovery primitive, not a
# finished document-search function.
# --------------------------------------------------------------------------

def query_shopify_suggest(domain, query, types=("product",), limit=10, session=None, timeout=DEFAULT_TIMEOUT):
    """
    Runs Shopify's built-in storefront search-suggest endpoint
    (`GET https://{domain}/search/suggest.json`) and returns the raw
    list of matched resources for the first requested type (default
    "product" -- Shopify also supports "article", "page", "query").
    Returns [] on any failure, a non-Shopify domain included (Shopify
    404s this path with a normal theme 404 page, not an error status, so
    a non-JSON response is treated the same as zero results).
    """
    session = _get_session(session)
    url = f"https://{domain}/search/suggest.json"
    params = {"q": query, "resources[type]": ",".join(types), "resources[limit]": limit}
    try:
        resp = session.get(url, headers=DEFAULT_HEADERS, params=params, timeout=timeout)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        results = resp.json().get("resources", {}).get("results", {})
    except ValueError:
        return []
    for t in types:
        key = t + "s" if not t.endswith("s") else t
        if key in results:
            return results[key]
    return []


# --------------------------------------------------------------------------
# Credential discovery: scan a vendor page's raw HTML for one of the four
# platforms' known front-end config shapes. Best-effort only -- every
# platform confirmed here embeds its credentials in server-rendered
# HTML/inline <script> blocks for a plain requests.Session() fetch (no
# JS execution) to find; a platform that only wires credentials up via a
# client-side JS bundle fetch (as Coveo org ids sometimes are -- see
# profiles/smith_nephew.py's Sitecore token dance, or profiles/siemens.py
# needing a browser trace originally) will not be found by this function
# and needs the same manual, one-time browser-network-trace approach
# philips.py's own docstring describes.
# --------------------------------------------------------------------------

_ALGOLIA_CONFIG_RE = re.compile(
    r'["\']?(?:applicationId|appId)["\']?\s*:\s*["\']([A-Z0-9]{6,12})["\'][^{}]{0,200}?'
    r'["\']?(?:apiKey|searchApiKey)["\']?\s*:\s*["\']([a-f0-9]{20,40})["\']',
    re.IGNORECASE,
)
_KLEVU_KEY_RE = re.compile(r'["\']?apiKey["\']?\s*:\s*["\'](klevu-[0-9]+)["\']')
_KLEVU_URL_RE = re.compile(r'["\']?search["\']?\s*:\s*["\'](https://[a-z0-9.-]*ksearchnet\.com/cs/v2/search)["\']')
_SWIFTYPE_KEY_RE = re.compile(r'["\']engineKey["\']\s*:\s*["\']([A-Za-z0-9]{15,30})["\']')
_COVEO_ORG_RE = re.compile(r'["\']?organizationId["\']?\s*[:=]\s*["\']([a-z0-9]{10,60})["\']', re.IGNORECASE)


def extract_platform_credentials(html):
    """
    Best-effort scan of one page's raw HTML for Algolia/Klevu/Swiftype/
    Coveo front-end credentials. Returns a dict shaped
    `{"platform": "algolia"|"klevu"|"swiftype"|"coveo", ...fields}` for
    the first platform recognized, or `{"platform": None}` if nothing
    matched. Checked in this order because a page can legitimately load
    more than one (e.g. a marketing-site Algolia widget alongside an
    unrelated Coveo LMS widget, per profiles/smith_nephew.py's docstring)
    -- Algolia/Klevu/Swiftype credentials are self-contained and safe to
    return as soon as found; a bare Coveo organizationId still needs a
    search_url/search_hub supplied by the caller since those are never
    inline next to it.
    """
    m = _ALGOLIA_CONFIG_RE.search(html)
    if m:
        return {"platform": "algolia", "app_id": m.group(1), "api_key": m.group(2)}
    key_m = _KLEVU_KEY_RE.search(html)
    url_m = _KLEVU_URL_RE.search(html)
    if key_m and url_m:
        return {"platform": "klevu", "api_key": key_m.group(1), "search_url": url_m.group(1)}
    m = _SWIFTYPE_KEY_RE.search(html)
    if m:
        return {"platform": "swiftype", "engine_key": m.group(1)}
    m = _COVEO_ORG_RE.search(html)
    if m:
        return {"platform": "coveo", "organization_id": m.group(1)}
    return {"platform": None}
