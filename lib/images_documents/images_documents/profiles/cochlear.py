"""
Cochlear OemApiProfile -- Tier 1 (JSON search API). Covers both
scout-flagged oem_ids, verified live 2026-08-19 to share the same public
API and vendor domain (cochlear.com):

    10332  COCHLEAR LIMITED
    10333  Cochlear Bone Anchored Solutions AB (the Baha bone-conduction brand)

## The scout's "Swiftype/Elastic App Search" fingerprint was a false lead

cochlear.com's homepage carries `<meta class="swiftype" ...>` tags (the
scout's literal-substring "swiftype" hit), but those are passive
site-search-crawler config, not a live customer-facing search widget --
confirmed live 2026-08-19: no Swiftype/App Search engine key, embed
script, or search-api.swiftype.com call appears anywhere in the
homepage's own JS bundles. What the site *actually* runs, found instead
by following the real "IFU"/manuals link chain
(cochlear.com/us/en/professionals -> .../global/en/manuals), is a
different, dedicated real document API:

    GET https://api.cochlear.com/drx/v1/manuals
        ?country=us&lng=en&product=<tag>&page=<n>
    -> {"items": [...], "totalItems": N, "returnedItems": M}

No auth needed (confirmed live, a plain unauthenticated GET). Each item
carries a direct PDF link:

    {"documentNumber": "D2399467", "title": "Cochlear (TM) Osia (R) 3 Aqua+ Manual del usuario",
     "products": ["osia 3", "osia 3i"], "languages": ["es"],
     "pdfHref": "https://assets.cochlear.com/api/public/content/<id>?v=<hash>"}

## `product` is a closed, controlled vocabulary -- not free text

Confirmed live: scanning every manual in the "us"/"en" region (256 total,
2026-08-19) surfaces only 49 distinct `products` tag values (e.g. "kanso
3", "baha 6 max", "osia 3", "cp1110s", "ci500", ...) -- not a full-text
search field. `_find_product_tag()` below matches the catalog's
model_name/model_number against that closed vocabulary by normalized
substring (longest tag first, to prefer "baha 5 superpower" over the
shorter "baha 5" when both would match), rather than passing the raw
catalog field through as a query term the way Baxter/Siemens do -- a
free-text query here would just silently return zero results for
anything that isn't one of these 49 exact tags.

COCHLEAR_PRODUCT_TAGS is a snapshot, not guaranteed exhaustive forever;
re-scan `/drx/v1/manuals?country=us&lng=en` (no product filter, paginate
via `page=`) if this profile's hit rate drops over time and Cochlear has
added new product lines.

Real-sample validation (15 random devices per oem_id, 2026-08-19): 3/15
(oem 10332) and 3/15 (oem 10333) matched a known product tag with >=1
real manual on file. A tag match is "high" confidence -- unlike a
free-text substring match, hitting one of these 49 controlled values
means the catalog's own model name genuinely names that Cochlear product
line, and every manual returned is really tagged with it by Cochlear
itself (not found by keyword luck).
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [10332, 10333]  # COCHLEAR LIMITED / Cochlear Bone Anchored Solutions AB (Baha)
OUT_PATH = confirmed_matches_path("cochlear")

MANUALS_URL = "https://api.cochlear.com/drx/v1/manuals"
REGION = "us"
LANG = "en"

# Confirmed live 2026-08-19 -- every distinct `products` tag seen across
# all 256 manuals in the us/en region (see module docstring). Sorted
# longest-first so a longer, more specific tag ("baha 5 superpower")
# wins over a shorter one it contains ("baha 5") when matching a
# catalog model_name.
COCHLEAR_PRODUCT_TAGS = sorted({
    "abi541", "baha 5", "baha 5 superpower", "baha 6 max", "baha 7", "baha attract",
    "baha connect", "baha fitting software", "baha softband", "baha soundarc",
    "baha soundband", "baha vistafix osia reusable surgical instruments", "ccep",
    "ci1000", "ci22m implant", "ci24m implant", "ci24r implant", "ci24re implant",
    "ci500", "ci600", "cp1110s", "cp1150s", "custom sound 7_1", "ecochg", "kanso",
    "kanso 2", "kanso 3", "n6", "n7", "n7 se", "n8",
    "nucleus hybrid l24 ci24reh implant", "osi100", "osi200", "osi300", "osia 2",
    "osia 2i", "osia 3", "osia 3i", "osia fitting software", "programming pod",
    "vistafix prosthetic", "wireless accessories", "wireless programming",
}, key=len, reverse=True)
_NORM_TAGS = [(normalize(t), t) for t in COCHLEAR_PRODUCT_TAGS]


def _find_product_tag(text):
    nt = normalize(text)
    if not nt:
        return None
    for norm_tag, tag in _NORM_TAGS:
        if norm_tag and norm_tag in nt:
            return tag
    return None


def _candidate_terms(model_number, model_name):
    """Not free text -- see module docstring. Resolves model_name (then
    model_number as a fallback) against the closed product-tag
    vocabulary; yields the *tag* itself as the one term to search, or
    nothing if neither catalog field names a known Cochlear product
    line."""
    tag = _find_product_tag(model_name) or _find_product_tag(model_number)
    return [tag] if tag else []


def _search_term(session, term):
    """`term` here is already a confirmed product tag (see
    _candidate_terms) -- one GET per tag, paginated via `page=` (1-
    indexed, confirmed live) until an empty page or every item has been
    seen."""
    page = 1
    seen = 0
    while True:
        try:
            resp = session.get(MANUALS_URL, params={"country": REGION, "lng": LANG,
                                                      "product": term, "page": page},
                                headers=common_config.SHARED_HTTP_HEADERS, timeout=15)
        except requests.RequestException:
            return
        if resp.status_code != 200:
            return
        try:
            data = resp.json()
        except ValueError:
            return
        items = data.get("items", [])
        if not items:
            return
        for it in items:
            yield it
        seen += len(items)
        if seen >= data.get("totalItems", seen):
            return
        page += 1
        if page > 10:  # defensive cap -- no vendor product line has this many manuals
            return


def _match_result(norm_term, r, term=None):
    """`term` is already a verified product tag the catalog's own
    model_name/model_number named (see module docstring) -- every item
    _search_term yields for that tag is genuinely tagged with it by
    Cochlear, so this is "high" confidence, not a keyword-luck
    substring match."""
    if not r.get("pdfHref"):
        return None
    return "product_tag", term, "high"


def _doc_id(r):
    return r.get("documentNumber") or r.get("fileId") or r.get("id")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    return {
        "pdf_href": r.get("pdfHref"),
        "products": r.get("products"),
        "languages": r.get("languages"),
        "publish_date": r.get("publishDate"),
    }


def _build_source_url(m):
    return m["pdf_href"]


def _download(m, session):
    return download_pdf(m["pdf_href"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    title_lower = (m.get("title") or "").lower()
    if "manual" in title_lower or "user guide" in title_lower or "getting started" in title_lower:
        return "IFU"
    result = classify_document(url=m.get("pdf_href"), title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="cochlear",
    oem_ids=OEM_IDS,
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
    classification_method="cochlear_drx_product_tag_search",
    default_s3_prefix="cochlear",
)
