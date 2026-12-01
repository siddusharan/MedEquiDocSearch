"""
CooperSurgical, Inc. (oem_id 1943) OemApiProfile -- Tier 1 (JSON search
API), Algolia. Discovered live 2026-08-19: coopersurgical.com is a
WordPress site running the "WP Search with Algolia" plugin, indexing
every post/page/product into one Algolia index.

## What was found (confirmed live)

    window.algolia = {"application_id":"LHY3IWOKMQ","search_api_key":"0577e3e903622015073002b7a7dee3dd",
                       "indices":{"searchable_posts":{"name":"csi_searchable_posts", ...}}}

...queried directly, no auth beyond that public front-end key (stable
across repeat requests, unlike Sterngold/Smith & Nephew/Dentsply's
short-lived signed tokens -- confirmed live this is the plugin's plain
public search-only API key, not a session-scoped credential, so no
refresh-on-401 logic is needed here):

    POST https://LHY3IWOKMQ-dsn.algolia.net/1/indexes/csi_searchable_posts/query
    Headers: X-Algolia-API-Key, X-Algolia-Application-Id
    Body: {"query": "<term>", "hitsPerPage": N}

## Two-step lookup, same shape as profiles/sterngold.py

This Algolia index holds WordPress *pages* (post_type "product", "post",
...), not documents directly. Each `post_type=="product"` hit's
`permalink` is a real product page; that page's own HTML carries a
"Documents" accordion (`<a class="document-name" href="...">`) listing
every attached PDF -- IFUs, brochures, spec sheets, and (often) a shared
multi-product "Surgical Catalog" PDF. Confirmed live 2026-08-19 this
selector is stable and needs no JS execution (plain server-rendered
WordPress/Divi markup).

## Real matching (confirmed live 2026-08-19)

15 randomly sampled oem_id 1943 devices: searching by model_number then
model_name, restricted to `post_type=="product"` hits whose title
substring-matches the search term, then scraping that product page's
document accordion: 6/15 produced >=1 real attached PDF (Dual-Port
Curette -> Surgical Catalog, Uni-Sem Catheter -> its own dedicated IFU,
ORIGIO Sequential Series -> a Product Data Sheet, ...). "High" confidence
only when the *product page title itself* matched the search term
(proving the right product was found); the attached document's own title
is just carried along as-is (may be a device-specific IFU or a shared
catalog -- both staged, since either is a legitimate reference document
for that device, same as Baxter treating any document library hit as
equally confirmed once the API has already narrowed to the right SKU).
"""
import re
import requests
from bs4 import BeautifulSoup

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [1943]  # Coopersurgical, Inc. -- only oem_id in catalog.oem_details flagged by the scout
OUT_PATH = confirmed_matches_path("coopersurgical")

APP_ID = "LHY3IWOKMQ"
API_KEY = "0577e3e903622015073002b7a7dee3dd"
INDEX = "csi_searchable_posts"
SEARCH_URL = f"https://{APP_ID}-dsn.algolia.net/1/indexes/{INDEX}/query"
SEARCH_HEADERS = {"X-Algolia-API-Key": API_KEY, "X-Algolia-Application-Id": APP_ID,
                   "Content-Type": "application/json"}
HITS_PER_PAGE = 8


def _algolia_query(session, term):
    try:
        resp = session.post(SEARCH_URL, headers=SEARCH_HEADERS,
                             json={"query": term, "hitsPerPage": HITS_PER_PAGE}, timeout=15)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        return resp.json().get("hits", [])
    except ValueError:
        return []


def _fetch_documents(session, product_url):
    """Every `<a class="document-name">` on one product page -- see
    module docstring. Typically zero, one, or a handful (IFU + shared
    catalog PDFs)."""
    try:
        resp = session.get(product_url, headers=common_config.SHARED_HTTP_HEADERS, timeout=15)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    out = []
    for a in soup.select("a.document-name"):
        href = a.get("href")
        if not href:
            continue
        out.append((a.get_text(strip=True), href))
    return out


def _search_term(session, term):
    for hit in _algolia_query(session, term):
        if hit.get("post_type") != "product":
            continue
        product_url = hit.get("permalink")
        if not product_url:
            continue
        for doc_title, href in _fetch_documents(session, product_url):
            yield {
                "product_id": hit.get("post_id"),
                "product_title": hit.get("post_title"),
                "product_url": product_url,
                "doc_title": doc_title,
                "doc_url": href,
            }


def _match_result(norm_term, r, term=None):
    """"High" only when the product page's own title matches the search
    term -- proof the right device/product was found (see module
    docstring); the attached document's own title is carried along
    as-is, whatever CooperSurgical titled it."""
    if norm_term and norm_term in normalize(r.get("product_title")):
        return "product_title", r.get("product_title"), "high"
    return None


def _doc_id(r):
    return f"{r['product_id']}:{normalize(r['doc_url'])}"


def _doc_title(r):
    return r["doc_title"]


def _extra_fields(r):
    return {
        "found_on_url": r["product_url"],
        "product_title": r["product_title"],
        "doc_url": r["doc_url"],
    }


def _build_source_url(m):
    return m["doc_url"]


def _download(m, session):
    return download_pdf(m["doc_url"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    title_lower = (m.get("title") or "").lower()
    if "instruction" in title_lower or "ifu" in title_lower:
        return "IFU"
    result = classify_document(url=m.get("doc_url"), title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="coopersurgical",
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
    classification_method="coopersurgical_algolia_product_search",
    default_s3_prefix="coopersurgical",
)
