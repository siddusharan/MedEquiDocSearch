"""
Sterngold Dental LLC OemApiProfile -- Tier 1 (JSON search API), same tier
as Baxter/Siemens, but a two-step lookup instead of one: Sterngold's
storefront (sterngold.com, Magento 2) has no document-search API of its
own -- the site-wide search box is Algolia, indexing *products*, not
documents. Discovered live 2026-08-14:

  1. Query Algolia's products index by model_number (SKU) -> exact hit
     gives the product's own page URL and price, same as any anonymous
     visitor's search-box query would.
  2. That product page (plain server-rendered HTML, no JS execution
     needed) carries a "Product Information" accordion tab built from
     the Amasty AM_File module -- one `<div class="am-fileline-wrapper">`
     per attached document (an IFU in every case checked so far), each
     with a human-written filename and a direct-download `<a href>`
     (`/amfile/file/download/file/{file_id}/product/{product_id}/`,
     serves real `application/pdf` bytes, no viewer/redirect step --
     unlike AliMed's Widen `/view/pdf/` shape, this is already the raw
     file).

This was originally scoped as a false positive (`docs/
oem_document_source_checklist.md`): true that the Algolia *widget* on the
site is only ever a live-typeahead product search, but that same Algolia
index is directly queryable over HTTP with the SKU as the query, and
returns an exact match -- the checklist's "storefront search only, no use
to us" conclusion held for the Widen catalog-crawl class, and missed that
the product page it points at makes the real per-SKU document publicly
walkable field-by-field.

## The Algolia credential is short-lived, not a fixed secret

`window.algoliaConfig.apiKey` on every sterngold.com page is an Algolia
"secured API key" -- a signed, search-only, IP/session-scoped token with a
`validUntil` unix timestamp baked into it (confirmed live 2026-08-14:
~24h from page-load). It cannot be hardcoded like Baxter/Siemens' stable
API URLs; `_ensure_algolia_creds()` below fetches one cheap page once per
run (module-level cache, not per-device) and re-fetches automatically if
a query 401s/403s mid-run. This is the same public, unauthenticated
front-end key any anonymous browser tab receives -- not a bypass of
anything, and not a document-download credential (Amasty's PDF links need
no auth at all, confirmed live).

## Confirmed live 2026-08-14 across 3 different product lines

    SKU 904739 (ORA Implant Abutment 5.0mm)   -> "610371 Rev G ORA IFU"
    SKU 904399 (Standard ERA Digital Spacer)  -> "610238_L_Prosthetics_IFU"
    SKU 904456 (Stern Snap Abutment Base 5mm) -> "610372_Rev_F_Stern_Snap_IFU"

All three: Algolia query by bare SKU returned exactly one hit with that
SKU, and the linked product page's Amasty tab held a real, live
(HTTP 200, `application/pdf`) document. No pagination/rate-limiting
observed at this volume -- see docs/PRODUCTION_PLAN.md before scaling to
the full ~1,631-device Sterngold catalog in one run.
"""
import json
import re
import requests
from bs4 import BeautifulSoup

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [7041]  # STERNGOLD DENTAL LLC -- the only Sterngold record in catalog.oem_details
OUT_PATH = confirmed_matches_path("sterngold")

BASE_URL = "https://www.sterngold.com"
CONFIG_PAGE_URL = f"{BASE_URL}/downloads"  # any real page works -- this one's cheap and static
PRODUCTS_INDEX_SUFFIX = "_products"  # Algolia Magento extension convention: "{indexName}_products"
HITS_PER_PAGE = 5  # a bare-SKU query should return ~1 exact hit; a few extra catches near-duplicates

_ALGOLIA_CONFIG_RE = re.compile(r"window\.algoliaConfig\s*=\s*(\{)")
_AMFILE_ID_RE = re.compile(r"/file/(\d+)/product/(\d+)/")

# Module-level cache: {"app_id":..., "api_key":..., "index":...} -- one
# Algolia config fetch per process, not per device (see module docstring
# on why the key is short-lived rather than a fixed secret).
_algolia_creds = None


def _extract_balanced_json(text, start_brace_pos):
    """Returns the substring from `start_brace_pos` through its matching
    closing brace, by depth-counting -- safer than a non-greedy regex
    here since algoliaConfig's own JSON is large and could plausibly
    contain a literal '};' inside a nested string value."""
    depth = 0
    for i in range(start_brace_pos, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start_brace_pos:i + 1]
    return None


def _ensure_algolia_creds(session, force_refresh=False):
    """Fetches (and caches) the current Algolia applicationId/apiKey/
    indexName by loading one real sterngold.com page and parsing
    `window.algoliaConfig` out of it -- see module docstring for why this
    can't just be a fixed constant."""
    global _algolia_creds
    if _algolia_creds is not None and not force_refresh:
        return _algolia_creds
    resp = session.get(CONFIG_PAGE_URL, headers=common_config.SHARED_HTTP_HEADERS, timeout=15)
    resp.raise_for_status()
    m = _ALGOLIA_CONFIG_RE.search(resp.text)
    if not m:
        raise RuntimeError("sterngold.py: window.algoliaConfig not found on config page -- "
                            "site markup may have changed")
    blob = _extract_balanced_json(resp.text, m.start(1))
    cfg = json.loads(blob)
    _algolia_creds = {
        "app_id": cfg["applicationId"],
        "api_key": cfg["apiKey"],
        "index": cfg["indexName"] + PRODUCTS_INDEX_SUFFIX,
    }
    return _algolia_creds


def _algolia_query(session, term, retried=False):
    """One Algolia products-index search for `term`. Returns a list of
    hit dicts (possibly empty). Refreshes credentials once and retries on
    401/403 (expired secured key) before giving up."""
    creds = _ensure_algolia_creds(session)
    url = f"https://{creds['app_id']}-dsn.algolia.net/1/indexes/{creds['index']}/query"
    headers = {
        "X-Algolia-API-Key": creds["api_key"],
        "X-Algolia-Application-Id": creds["app_id"],
        "Content-Type": "application/json",
    }
    try:
        resp = session.post(url, headers=headers, json={"query": term, "hitsPerPage": HITS_PER_PAGE},
                             timeout=15)
    except requests.RequestException:
        return []
    if resp.status_code in (401, 403) and not retried:
        _ensure_algolia_creds(session, force_refresh=True)
        return _algolia_query(session, term, retried=True)
    if resp.status_code != 200:
        return []
    try:
        return resp.json().get("hits", [])
    except ValueError:
        return []


def _fetch_attachments(session, product_url):
    """Fetches one product page and returns a list of
    (filename, download_url, file_id) for every Amasty file attachment on
    it -- typically zero or one, occasionally more (e.g. an IFU plus a
    separate spec sheet). Plain server-rendered HTML, no JS needed."""
    try:
        resp = session.get(product_url, headers=common_config.SHARED_HTTP_HEADERS, timeout=15)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    out = []
    for wrapper in soup.select("div.am-fileline-wrapper"):
        name_el = wrapper.select_one("span.am-filename")
        link_el = wrapper.select_one("a.am-filelink")
        if not name_el or not link_el or not link_el.get("href"):
            continue
        href = link_el["href"]
        m = _AMFILE_ID_RE.search(href)
        file_id = m.group(1) if m else href
        out.append((name_el.get_text(strip=True), href, file_id))
    return out


def _search_term(session, term):
    """Yields one synthetic result dict per Amasty attachment found on
    each Algolia hit's product page for `term`. A term with no Algolia
    hit, or a hit whose product page carries no attachment, yields
    nothing -- exactly like a document-search API returning zero
    results, from the generic engine's point of view."""
    for hit in _algolia_query(session, term):
        # Most hits carry a plain string `sku`, but Algolia also indexes
        # Sterngold's Magento "bundle" products with a *list* of every
        # child SKU (confirmed live 2026-08-14, e.g. a "Bundle" product
        # covering ['904632-B', '904123', '904632', '904130']) -- keep
        # the raw shape for exact-match checking in _match_result, and a
        # flattened display string for storage/S3-key use.
        sku_raw = hit.get("sku") or ""
        sku_display = "/".join(sku_raw) if isinstance(sku_raw, list) else sku_raw
        product_name = hit.get("name") or ""
        product_url = hit.get("url") or ""
        object_id = hit.get("objectID") or ""
        if not product_url:
            continue
        for filename, href, file_id in _fetch_attachments(session, product_url):
            download_url = href if href.startswith("http") else BASE_URL + href
            yield {
                "sku": sku_display,
                "sku_raw": sku_raw,
                "product_name": product_name,
                "product_url": product_url,
                "objectID": object_id,
                "am_filename": filename,
                "am_url": download_url,
                "file_id": file_id,
            }


def _match_result(norm_term, r, term=None):
    """Exact-SKU match (the expected case, since we searched Algolia by
    SKU in the first place) is high confidence; a hit whose SKU doesn't
    match but whose product name contains the term is kept as medium --
    covers a model_name search term or an Algolia typo-tolerant near
    match, worth a human glance rather than silently dropping.

    `sku_raw` can be a single string or (for Magento "bundle" products) a
    list of every child SKU -- checked as exact-match-against-any-member
    either way, never substring, so a bundle covering SKU "904123" isn't
    also claimed as a match for a device whose model_number is "123"."""
    sku_raw = r.get("sku_raw")
    candidates = sku_raw if isinstance(sku_raw, list) else [sku_raw]
    if any(normalize(c) == norm_term for c in candidates if c):
        return "sku", r.get("sku"), "high"
    name_norm = normalize(r.get("product_name"))
    if norm_term and norm_term in name_norm:
        return "product_name", r.get("product_name"), "medium"
    return None


def _doc_id(r):
    return f"{r['objectID']}:{r['file_id']}"


def _doc_title(r):
    return r["am_filename"]


def _extra_fields(r):
    return {
        "found_on_url": r["product_url"],
        "am_url": r["am_url"],
        "sku": r["sku"],
        "product_name": r["product_name"],
        "file_id": r["file_id"],
        "objectID": r["objectID"],
    }


def _build_source_url(m):
    return m["am_url"]


def _download(m, session):
    # process_match always calls profile.download(m, None) -- download_pdf
    # falls back to the bare `requests` module when session is None, which
    # is fine here: the amfile download endpoint needs no auth/cookies
    # (confirmed live -- a plain unauthenticated GET returns the PDF).
    return download_pdf(_build_source_url(m), session=session,
                         headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    """Every attachment seen so far is titled "...IFU" -- prefer that
    explicit signal over a keyword guess; falls through to this project's
    general classifier, then the same "Specification Sheet" default
    Baxter/Siemens use for their own unmapped-type tail."""
    if "ifu" in (m.get("title") or "").lower():
        return "IFU"
    result = classify_document(url=m.get("am_url"), title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['sku']}_{m['file_id']}.pdf"


PROFILE = OemApiProfile(
    name="sterngold",
    oem_ids=OEM_IDS,
    out_path=OUT_PATH,
    search_term=_search_term,
    match_result=_match_result,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=5,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="sterngold_algolia_sku_search",
    default_s3_prefix="sterngold",
)
