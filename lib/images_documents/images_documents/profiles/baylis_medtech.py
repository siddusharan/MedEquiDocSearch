"""
Baylis Médicale Cie Inc / Baylis Medical (oem_id 8241) OemApiProfile --
Tier 1 (JSON search API), plain WordPress REST. Discovered live
2026-08-19: baylismedtech.com/resources redirects to
baylismedtech.com/resources/, a standard WordPress media library page
(no marketing SPA, no Coveo/Algolia in front of it).

## Confirmed live -- the real search endpoint is WordPress core's own
## `wp/v2/media` REST route, filtered to PDFs

    GET https://baylismedtech.com/wp-json/wp/v2/media
        ?search=<term>&media_type=application&per_page=N&page=N
    -> [{"title": {"rendered": "..."}, "source_url": "https://...pdf",
         "mime_type": "application/pdf", ...}, ...]

No auth, no API key -- WordPress's REST API is public by default for
published attachments. `media_type=application` is confirmed live to
return only non-image uploads (156 total in this library, all PDFs on
inspection -- brochures, IFUs, ordering guides, technical dossiers).
Standard WP REST pagination headers (`X-WP-Total`, `X-WP-TotalPages`)
confirm the full library size up front.

## `search` matches only the attachment's WordPress *title* (a filename-
## derived string), not full document text

Confirmed live: `search=ProTrack` and `search=RFP-100A` (both literal
catalog identifiers) return real, on-target IFU/brochure PDFs (e.g.
"PRM-00092 EN ProTrack Brochure", "DMR-00576C_RFP-100A_IFU_3.3_V23_EN").
But several other real catalog product lines in this same sample
(VersaCross, NRG, DEX-14) return zero hits -- confirmed live by paging
through the full 156-item library and grepping every title, these
product families simply have no PDF uploaded under a matching filename,
not a search-quality problem. This is a real, if partial, document
library: `_candidate_terms` tries model_number then model_name verbatim
(same shape as baxter.py/siemens.py), and a device with no real Baylis
document just yields zero matches rather than a false positive.

Real-sample validation (2026-08-19, 15 devices from
catalog.device_details oem_id=8241): 6/15 devices matched >=1 real PDF.
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [8241]  # Baylis Médicale Cie Inc
OUT_PATH = confirmed_matches_path("baylis_medtech")

MEDIA_URL = "https://baylismedtech.com/wp-json/wp/v2/media"
PER_PAGE = 20
REQUEST_TIMEOUT = 15


def _candidate_terms(model_number, model_name):
    terms = []
    for t in (model_number, model_name):
        if t and t.strip():
            terms.append(t.strip())
    return terms


def _search_term(session, term):
    try:
        resp = session.get(MEDIA_URL, params={"search": term, "media_type": "application",
                                                "per_page": PER_PAGE},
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
        return "title", title  # high (default) -- catalog identifier verbatim in the doc's own title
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
    name="baylis_medtech",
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
    classification_method="baylis_medtech_wp_media_search",
    default_s3_prefix="baylis_medtech",
)
