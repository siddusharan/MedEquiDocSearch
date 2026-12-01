"""
Merit Medical Systems, Inc. (oem_id 3547) OemApiProfile -- Tier 1 (JSON
search API), plain WordPress REST. Discovered live 2026-09-21 while
investigating the one-time-buy segment's "unlabeled same-origin JSON
endpoint" scout hits: merit.com/customer-support redirects to
www.merit.com, a standard WordPress media library site -- same shape as
profiles/baylis_medtech.py (no marketing SPA, no Coveo/Algolia).

## Confirmed live -- the real search endpoint is WordPress core's own
## `wp/v2/media` REST route, filtered to PDFs (same as baylis_medtech.py)

    GET https://www.merit.com/wp-json/wp/v2/media
        ?search=<term>&media_type=application&per_page=N
    -> [{"title": {"rendered": "..."}, "source_url": "https://...pdf",
         "mime_type": "application/pdf", ...}, ...]

No auth needed. Confirmed live with real catalog terms: "Performa" (a
real model_name in catalog.device_details oem_id=3547) returns 6 real
PDFs (a data sheet, a radial brochure, catalog documents); "IFU" alone
returns 193 total documents library-wide, confirming this is a real,
substantial document library, not an empty/decoy endpoint.

## catalog.device_details' model_number field is unusable for this OEM

Merit's own catalog rows have junk/placeholder model_number values (a
literal "D", "T", or "Initial Release" -- a pre-existing data quality
issue in this OEM's catalog import, not something to work around here).
`_candidate_terms` therefore searches model_name ONLY, unlike
baylis_medtech's model_number-then-model_name order -- model_name is
where the real, searchable product name lives (e.g. "RadRest",
"Performa", "basixCOMPAK").
"""
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [3547]  # Merit Medical Systems, Inc.
OUT_PATH = confirmed_matches_path("merit")

MEDIA_URL = "https://www.merit.com/wp-json/wp/v2/media"
PER_PAGE = 20
REQUEST_TIMEOUT = 15


def _candidate_terms(model_number, model_name):
    # model_number is junk for this OEM (see module docstring) --
    # model_name only.
    if model_name and model_name.strip():
        return [model_name.strip()]
    return []


def _search_term(session, term):
    try:
        resp = session.get(MEDIA_URL, headers=common_config.SHARED_HTTP_HEADERS,
                            params={"search": term, "media_type": "application", "per_page": PER_PAGE},
                            timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return
    if resp.status_code != 200:
        return
    try:
        data = resp.json()
    except ValueError:
        return
    if not isinstance(data, list):
        return
    for r in data:
        if r.get("mime_type") == "application/pdf":
            yield r


def _match_result(norm_term, r, term=None):
    title = (r.get("title") or {}).get("rendered") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title
    return None


def _doc_id(r):
    return r.get("id")


def _doc_title(r):
    return (r.get("title") or {}).get("rendered")


def _extra_fields(r):
    return {"source_url": r.get("source_url"), "slug": r.get("slug")}


def _build_source_url(m):
    return m["source_url"]


def _download(m, session):
    return download_pdf(m["source_url"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["source_url"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="merit",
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
    classification_method="merit_wp_media_search",
    default_s3_prefix="merit",
)
