"""
Cefaly Technology SPRL (oem_id 1713) OemApiProfile -- Tier 1 (JSON search
API). Discovered live 2026-08-31 starting from the user-supplied evidence
URL, cefaly.us/support -- that redirects to the vendor's real site,
www.cefaly.com (a WordPress + Shopify storefront; the /support path
itself 301s straight to the homepage, no dedicated support page exists).

## What was found (confirmed live 2026-08-31)

WordPress's own built-in REST API is exposed, unauthenticated, at the
standard path and genuinely supports server-side filtering (confirmed
live: `mime_type` narrows 95 mixed media items down to exactly the 16
real PDFs; `search` narrows further to only the ones matching a keyword,
e.g. 6 real "Connected"-branded manuals/quick-start guides out of the 16
when searching "connected") -- not a coincidental result count, verified
both with and without the params:

    GET https://www.cefaly.com/wp-json/wp/v2/media?search=<term>&mime_type=application/pdf&per_page=50

Each result's `source_url` is a plain, same-origin `/wp-content/uploads/`
PDF -- confirmed live these download directly with a plain
`requests.Session()`, no auth/cookies needed.

## The real matching problem

This OEM's one catalog device carries the vendor's own product-line name
directly in its model_number ("CEFALY Connected Bundle VA") -- the
catalog's model_name field is just the brand itself ("Cefaly®", not
useful as a search term since every Cefaly device/document shares it).
Cefaly's real document set is split across (at least) two hardware
generations/lines, "Connected" and "Enhanced" (confirmed live: 6
Connected-branded PDFs, 9 Enhanced-branded PDFs, 1 line-agnostic quick-
start poster) -- `_candidate_terms` extracts just the line-name word
following "CEFALY" in model_number via regex (-> "Connected" here) so
the search only pulls the line that actually matches this device, not
both. A future Cefaly catalog device following the same
"CEFALY <Line> ..." model_number convention gets the right line searched
automatically; one that doesn't falls back to trying the model_number
verbatim (matches nothing today, but fails safe rather than silently
skipping the device).
"""
import re

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 1713  # Cefaly Technology SPRL
API_URL = "https://www.cefaly.com/wp-json/wp/v2/media"
OUT_PATH = confirmed_matches_path("cefaly")
NUMBER_OF_RESULTS = 50
REQUEST_TIMEOUT = 15
S3_PREFIX = "cefaly"

# Cefaly's own product-line word in "CEFALY <Line> ..." model_numbers,
# e.g. "CEFALY Connected Bundle VA" -> "Connected" -- see module
# docstring for why this (not the shared brand-only model_name) is the
# real, distinguishing search term.
_LINE_RE = re.compile(r"CEFALY\s+([A-Za-z]+)", re.IGNORECASE)


def _candidate_terms(model_number, model_name):
    """Extracts the product-line word from model_number if it follows
    the "CEFALY <Line> ..." convention; falls back to model_number
    verbatim (and then model_name) so a device that doesn't follow the
    convention still gets a search attempt rather than none."""
    terms = []
    match = _LINE_RE.search(model_number or "")
    if match:
        terms.append(match.group(1).strip())
    for val in (model_number, model_name):
        if val and val.strip() and val.strip() not in terms:
            terms.append(val.strip())
    return terms


def _search_term(session, term):
    """One request per term against WordPress's own REST media search,
    server-side filtered to PDFs only (confirmed live -- see module
    docstring)."""
    params = {"search": term, "mime_type": "application/pdf", "per_page": NUMBER_OF_RESULTS}
    try:
        resp = session.get(API_URL, params=params, headers=common_config.SHARED_HTTP_HEADERS,
                            timeout=REQUEST_TIMEOUT)
        data = resp.json()
    except Exception:
        return
    if not isinstance(data, list):
        return
    for r in data:
        yield r


def _match_result(norm_term, r, term=None):
    """The search API already server-side-filtered on `term`, so any
    result returned genuinely contains it -- this just confirms a plain
    substring match against the title for this project's usual
    match_field/confidence bookkeeping (same shape as baxter.py)."""
    title = (r.get("title") or {}).get("rendered") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title
    return None


def _doc_id(r):
    return r.get("id")


def _doc_title(r):
    return (r.get("title") or {}).get("rendered")


def _extra_fields(r):
    return {"source_url": r.get("source_url"), "mime_type": r.get("mime_type")}


def _build_source_url(m):
    return m["source_url"]


def _download(m, session):
    return download_pdf(m["source_url"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["source_url"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["source_url"].rsplit("/", 1)[-1]


PROFILE = OemApiProfile(
    name="cefaly",
    oem_ids=[OEM_ID],
    out_path=OUT_PATH,
    candidate_terms=_candidate_terms,
    search_term=_search_term,
    match_result=_match_result,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=10,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="cefaly_wp_media_search",
    default_s3_prefix=S3_PREFIX,
)
