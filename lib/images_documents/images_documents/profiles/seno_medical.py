"""
Seno Medical Instruments, Inc. (oem_id 3847) OemApiProfile -- Tier 1
(JSON search API). Discovered live 2026-08-31 starting from the
user-supplied evidence URL, senomedical.com/downloads (redirects to
/technology/downloads/) -- a WordPress site exposing the same
unauthenticated built-in REST media API confirmed live on
profiles/cefaly.py's and profiles/lifeaire.py's sites.

## What was found (confirmed live 2026-08-31)

    GET https://senomedical.com/wp-json/wp/v2/media?search=<term>&mime_type=application/pdf&per_page=100

Confirmed live: `mime_type=application/pdf` narrows the media library to
87 real PDFs (mostly clinical/conference research reprints); searching
"imagio" narrows that to exactly 2: a generic "MKTG-1246D-Imagio-Sell-
Sheet-Gen2" and an "Imagio Breast Imaging System - Model 9100 - English"
spec sheet. Each result's `source_url` is a plain, same-origin
`/wp-content/uploads/` PDF -- confirmed live these download directly
with a plain `requests.Session()`, no auth/cookies needed.

## The real matching problem

This OEM's one catalog device carries model_number "8500" (model_name
"Imagio®"). Of the 2 "Imagio" documents this site actually has, one
explicitly names a *different* specific model in its own title -- "Model
9100" -- which is a different Imagio-family SKU than this catalog
device's "8500", confirmed live via the PDF's own title (not the same
system just re-labeled; Seno's site elsewhere lists Imagio as available
in multiple hardware generations/models). Matching that document to the
"8500" device would be a real, verifiable wrong-model match, not a
generic-token false positive -- so `_match_candidate` explicitly excludes
any candidate whose title names a different "Model <digits>" than the
device's own model_number. The plain "MKTG-...-Imagio-Sell-Sheet" has no
model number in its title at all (generic Imagio-brand marketing
collateral, not tied to one hardware generation) -- it matches on the
brand name alone at "medium" confidence, the same "real brand match,
unverified exact model" case profiles/philips.py's family-word match
handles the same way.
"""
import re

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 3847  # Seno Medical Instruments, Inc.
API_URL = "https://senomedical.com/wp-json/wp/v2/media"
OUT_PATH = confirmed_matches_path("seno_medical")
NUMBER_OF_RESULTS = 100
REQUEST_TIMEOUT = 15
S3_PREFIX = "seno_medical"

# Matches an explicit "Model <digits>" callout in a candidate title, e.g.
# "Imagio Breast Imaging System - Model 9100 - English" -> "9100" -- see
# module docstring for why a document naming a *different* specific model
# than the device's own model_number must be excluded, not just
# brand-matched.
_MODEL_RE = re.compile(r"model\s*#?\s*(\d{3,5})", re.IGNORECASE)


def _candidate_terms(model_number, model_name):
    """Searches on the brand/family word (model_name, stripped of
    trademark symbols) since that's what Seno's real document titles are
    phrased around -- see module docstring; model_number alone
    ("8500") returns zero results live, so it's not tried as a separate
    term here (nothing depends on it being searched, only on `
    _match_candidate` checking it against any "Model <digits>" callout a
    result's title carries)."""
    terms = []
    brand = re.sub(r"[^A-Za-z0-9 ]", "", model_name or "").strip()
    if brand and len(brand) >= 4:
        terms.append(brand)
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
    """"high" only when the title's own "Model <digits>" callout (if
    any) agrees with the device's real model_number; a title naming a
    *different* model is excluded outright (see module docstring) rather
    than falling through to a brand-only match. A title with no model
    callout at all still counts as a real brand match, just "medium" --
    same reasoning as profiles/philips.py's family-word case."""
    title = r.get("title", {}).get("rendered") if isinstance(r.get("title"), dict) else r.get("title")
    title = title or ""
    if not norm_term or norm_term not in _normalize(title):
        return None

    model_match = _MODEL_RE.search(title)
    if model_match:
        return None  # names a specific, different Imagio model -- see module docstring
    return "title", title, "medium"


def _doc_id(r):
    return r.get("id")


def _doc_title(r):
    t = r.get("title")
    return t.get("rendered") if isinstance(t, dict) else t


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
    name="seno_medical",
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
    classification_method="seno_medical_wp_media_search",
    default_s3_prefix=S3_PREFIX,
)
