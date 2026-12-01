"""
Lifeaire Systems, LLC (oem_id 4588) OemApiProfile -- Tier 1 (JSON search
API). Discovered live 2026-08-31 starting from the user-supplied evidence
URL, lifeaire.com/resources -- that page turned out to be a blog-post
research index (peer-reviewed studies, white papers, conference posters),
not a document library, but the same WordPress site exposes its own
built-in REST media API unauthenticated (same shape confirmed live on
profiles/cefaly.py's site), which is the real, working document
mechanism here.

## What was found (confirmed live 2026-08-31)

    GET https://lifeaire.com/wp-json/wp/v2/media?search=<term>&mime_type=application/pdf&per_page=50

Confirmed live: `mime_type=application/pdf` narrows the media library to
exactly 22 real PDFs (product brochures/sheets/handouts, ASHRAE and RBMO
research reprints); `search` genuinely filters server-side (search=
"lifeline" -> exactly 1 result, "LifeAire-AireLifeLine-Product-Brochure",
verified against the un-filtered 22-item list rather than assumed).
Each result's `source_url` is a plain, same-origin `/wp-content/uploads/`
PDF -- confirmed live these download directly with a plain
`requests.Session()`, no auth/cookies needed.

## The real matching problem

This OEM has one catalog device, LA-AIRE-BCKT / "Aire~Lifeline" -- a
Lifeaire product-line name ("Aire~Lifeline") that shows up in real
document filenames as "AireLifeLine" (no separator). Searching the raw
model_name verbatim ("Aire~Lifeline") fails (the "~" and inconsistent
casing don't match WordPress's tokenized search), so `_candidate_terms`
strips the model_name down to its distinguishing brand suffix after
"Aire" (-> "Lifeline") -- confirmed live this is the term that actually
finds the real product brochure. Lifeaire's other real product lines in
this same media library (BioMid, BioLite, HCX, LSX, IVF, LTC, Purity,
VOC, PPE) are genuinely different products with their own separate
brochures, confirmed live -- none of them false-positive against
"Lifeline" since the search API only returns documents whose title
actually contains the searched word.
"""
import re

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 4588  # Lifeaire Systems, LLC
API_URL = "https://lifeaire.com/wp-json/wp/v2/media"
OUT_PATH = confirmed_matches_path("lifeaire")
NUMBER_OF_RESULTS = 50
REQUEST_TIMEOUT = 15
S3_PREFIX = "lifeaire"

# Lifeaire's product-line name follows "Aire" in model_name, e.g.
# "Aire~Lifeline" -> "Lifeline" -- see module docstring for why that
# stripped suffix (not the raw model_name with its "~" separator) is the
# real search term.
_LINE_RE = re.compile(r"Aire[^A-Za-z0-9]*([A-Za-z]+)", re.IGNORECASE)


def _candidate_terms(model_number, model_name):
    """Extracts the product-line word following "Aire" in model_name if
    present; falls back to model_number/model_name verbatim so a device
    that doesn't follow the convention still gets a search attempt."""
    terms = []
    match = _LINE_RE.search(model_name or "")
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
    match_field/confidence bookkeeping."""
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
    name="lifeaire",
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
    classification_method="lifeaire_wp_media_search",
    default_s3_prefix=S3_PREFIX,
)
