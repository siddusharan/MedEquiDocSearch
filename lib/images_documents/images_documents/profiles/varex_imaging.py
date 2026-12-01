"""
Varex Imaging Corporation (oem_ids 5663, 10876) OemApiProfile -- Tier 1
(JSON search API), WordPress -- but NOT the plain baylis_medtech/merit
shape, because this vendor's `wp/v2/media` server-side `search=` query is
unreliable at this library's real size (2,326 total documents,
confirmed live 2026-09-21): every `?search=<term>` request either 403s
or times out (>20s), while the exact same route WITHOUT a `search` param
(a plain paginated listing) returns cleanly in under a second. Rather
than fight an apparently slow/blocked server-side search query, this
profile fetches the ENTIRE media library ONCE via pagination (`per_page`
+ `page`, ~47 requests at the site's real per-page cap of 50) and
caches it in-process, then matches locally by title substring -- same
fetch-once-and-cache shape as profiles/young_innovations.py, just
reached for a different reason (an expensive/flaky remote search
instead of no search at all).

## Confirmed live (2026-09-21)

    GET https://www.vareximaging.com/wp-json/wp/v2/media
        ?media_type=application&per_page=50&page=N
    -> 50 items/page (NOT the 100 requested -- confirmed live the site
       caps per_page at 50 regardless of what's asked), 47 pages total
       for the confirmed X-WP-Total=2326.

Real content confirmed varied and real on inspection: product data
sheets ("B-220H_PDS"), ISO/MDSAP/MDR quality certificates, SDS letters,
terms of purchase -- not a decoy/empty library.
"""
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [5663, 10876]  # Varex Imaging Corporation
OUT_PATH = confirmed_matches_path("varex_imaging")

MEDIA_URL = "https://www.vareximaging.com/wp-json/wp/v2/media"
PER_PAGE = 50  # the site's own real cap, confirmed live -- asking for more still returns 50
MAX_PAGES = 60  # safety cap above the confirmed 47 real pages
REQUEST_TIMEOUT = 25

_MEDIA_CACHE = {"loaded": False, "items": []}


def _load_all_media(session):
    if _MEDIA_CACHE["loaded"]:
        return _MEDIA_CACHE["items"]
    items = []
    for page in range(1, MAX_PAGES + 1):
        try:
            resp = session.get(MEDIA_URL, headers=common_config.SHARED_HTTP_HEADERS, timeout=REQUEST_TIMEOUT,
                                params={"media_type": "application", "per_page": PER_PAGE, "page": page})
        except requests.RequestException:
            break
        if resp.status_code != 200:
            break
        try:
            data = resp.json()
        except ValueError:
            break
        if not isinstance(data, list) or not data:
            break
        items.extend(r for r in data if r.get("mime_type") == "application/pdf")
        if len(data) < PER_PAGE:
            break
    _MEDIA_CACHE["items"] = items
    _MEDIA_CACHE["loaded"] = True
    return items


def _candidate_terms(model_number, model_name):
    terms = []
    for t in (model_number, model_name):
        if t and t.strip():
            terms.append(t.strip())
    return terms


def _search_term(session, term):
    """Ignores real server-side search entirely (see module docstring) --
    filters the cached full library by title substring instead."""
    if not term:
        return
    norm_needle = normalize(term)
    if len(norm_needle) < 3:  # guard against short/generic terms matching too broadly across 2,326 docs
        return
    for r in _load_all_media(session):
        title = (r.get("title") or {}).get("rendered") or ""
        if norm_needle in normalize(title):
            yield r


def _match_result(norm_term, r, term=None):
    title = (r.get("title") or {}).get("rendered") or ""
    return "title", title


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
    name="varex_imaging",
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
    classification_method="varex_imaging_wp_media_cached_search",
    default_s3_prefix="varex_imaging",
)
