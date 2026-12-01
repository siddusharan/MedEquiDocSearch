"""
Smith & Nephew, Inc. (oem_id 3248) OemApiProfile -- Tier 1 (JSON search
API), Coveo. Discovered live 2026-08-19 starting from
www.smith-nephew.com's homepage (a Sitecore site running "Coveo For
Sitecore" -- the same JS UI framework family used on the search-redirect
page, distinct from the newer Coveo Headless/Atomic embed also present on
the homepage for an unrelated LMS-course widget).

## What was found (confirmed live)

The header search box posts to `/en/search-redirect?searchTerm=<q>`,
which 302s to `/en/search#q=<q>` -- a page whose `<div class="
hostedSearchPage">` carries the real Coveo Cloud connection info in plain
DOM attributes:

    data-search-endpoint-uri="https://platform-eu.cloud.coveo.com"
    data-organization-id="smithnephewproduction4jnuitpt"
    data-search-hub="mainSearch"

Coveo For Sitecore obtains a short-lived search token from the site's own
proxy endpoint (no browser/auth needed, confirmed live 2026-08-19):

    GET https://www.smith-nephew.com/coveo/rest/token
    -> {"token": "<JWT, ~24h validity, anonymous queryExecutor role>"}

...then queries Coveo Cloud directly with that token:

    POST https://platform-eu.cloud.coveo.com/rest/search/v2
         ?organizationId=smithnephewproduction4jnuitpt
    Authorization: Bearer <token>
    Body: {"q": "<term>", "searchHub": "mainSearch", "numberOfResults": N}

Same short-lived-credential shape as profiles/sterngold.py's Algolia
secured key (a public, unauthenticated front-end token, not a bypass of
anything) -- `_ensure_token()` below fetches one per process and refetches
on 401/403, same pattern.

## The real matching problem (confirmed live 2026-08-19)

This Coveo index is Smith & Nephew's whole public corporate/marketing
site (product pages, investor filings, brochures, surgical techniques --
`contenttype` facet values seen live: "Product Page", "Download", "News",
"Annual Report", "Investor presentation", ...), NOT a dedicated IFU/device
document library. Two consequences, mirroring profiles/philips.py's own
findings on a different vendor:

1. The catalog's own `model_number` (an internal SKU like "72203800")
   never appears in this index -- confirmed live across a 12-device
   sample, zero title-substring hits searching by raw model_number.
   `_family_word()` (same technique as Philips) strips `model_name` down
   to its leading distinguishing word before searching.

2. Even a real family-word hit is very often a "Product Page" (an html
   marketing page, not a downloadable file) rather than a real document.
   `match_result` only ever returns a match when the hit's own
   `raw.filetype` is "pdf" (the "Download" content type) -- confirmed
   live this is the actual document tier (brochures, surgical technique
   guides, DoC/compliance PDFs), never claiming a plain product page as a
   "document" match. Real-sample validation, 30 randomly chosen devices
   from oem_id 3248 (2026-08-19): 7/30 got a real, title-matching PDF this
   way (Spectron, EVOS, SL-PLUS MIA, BHR, META-TAN, NAVIO, ACUFEX) --
   comparable hit rate to Philips' own family-word tier. Always "medium"
   confidence (never "high"): a family-word/brochure match can't prove
   the exact catalog device row the way a real identifier match would.
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [3248]  # Smith & Nephew, Inc. -- only oem_id in catalog.oem_details flagged by the scout
OUT_PATH = confirmed_matches_path("smith_nephew")

TOKEN_URL = "https://www.smith-nephew.com/coveo/rest/token"
SEARCH_URL = "https://platform-eu.cloud.coveo.com/rest/search/v2?organizationId=smithnephewproduction4jnuitpt"
SEARCH_HUB = "mainSearch"
NUMBER_OF_RESULTS = 15

# Same generic-token role as Philips' PHILIPS_GENERIC_TOKENS / Grason-
# Stadler's GENERIC_TOKENS -- words too generic to trust as a
# distinguishing family word on their own (confirmed live: single words
# like "Camera"/"Monitor"/"Replace" match unrelated products by pure
# substring luck on this general-purpose corporate index).
SN_GENERIC_TOKENS = {
    "smith", "nephew", "system", "systems", "product", "products", "other",
    "with", "and", "the", "for", "surgical", "medical", "device", "kit",
}

# Module-level cache: the token JWT string. One fetch per process, not
# per device (see module docstring on why it's short-lived, not a fixed
# secret).
_token = None


def _ensure_token(session, force_refresh=False):
    global _token
    if _token is not None and not force_refresh:
        return _token
    resp = session.get(TOKEN_URL, headers=common_config.SHARED_HTTP_HEADERS, timeout=15)
    resp.raise_for_status()
    _token = resp.json()["token"]
    return _token


def _family_word(model_name):
    """Leading, non-generic word from model_name -- see module docstring
    point 1. Same technique as profiles/philips.py's _family_word()."""
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", model_name or ""):
        if len(word) >= 4 and word.lower() not in SN_GENERIC_TOKENS:
            return word
    return None


def _candidate_terms(model_number, model_name):
    """Family word first (the term that actually finds real documents),
    then the raw model_number (rarely returns anything, confirmed live,
    but worth trying -- a real identifier hit is the one case
    match_result could someday call "high" if this index ever indexes
    per-SKU documents)."""
    terms = []
    family = _family_word(model_name)
    if family:
        terms.append(family)
    if model_number and model_number.strip():
        terms.append(model_number.strip())
    return terms


def _search_term(session, term, retried=False):
    token = _ensure_token(session)
    body = {"q": term, "searchHub": SEARCH_HUB, "numberOfResults": NUMBER_OF_RESULTS}
    try:
        resp = session.post(SEARCH_URL, headers={"Authorization": f"Bearer {token}",
                                                   "Content-Type": "application/json"},
                             json=body, timeout=15)
    except requests.RequestException:
        return
    if resp.status_code in (401, 403) and not retried:
        _ensure_token(session, force_refresh=True)
        yield from _search_term(session, term, retried=True)
        return
    if resp.status_code != 200:
        return
    try:
        data = resp.json()
    except ValueError:
        return
    for r in data.get("results", []):
        yield r


def _match_result(norm_term, r, term=None):
    """Only a real downloadable file (raw.filetype == "pdf", the
    "Download" content type) counts as a document match -- a substring
    hit on a plain "Product Page" is real relevance but not a document to
    stage. Always "medium": see module docstring point 2 for why a
    family-word/brochure match can't be claimed as a verified per-device
    match the way Baxter/Siemens' identifier-gated hits can."""
    if (r.get("raw") or {}).get("filetype") != "pdf":
        return None
    title = r.get("title") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title, "medium"
    return None


def _doc_id(r):
    return r.get("uniqueId") or r.get("raw", {}).get("permanentid")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw", {})
    return {
        "uri": r.get("clickUri") or r.get("uri"),
        "contenttype": raw.get("contenttype"),
        "filetype": raw.get("filetype"),
    }


def _build_source_url(m):
    return m["uri"]


def _download(m, session):
    return download_pdf(m["uri"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["uri"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="smith_nephew",
    oem_ids=OEM_IDS,
    out_path=OUT_PATH,
    candidate_terms=_candidate_terms,
    search_term=_search_term,
    match_result=_match_result,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=3,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="smith_nephew_coveo_family_word_search",
    default_s3_prefix="smith_nephew",
)
