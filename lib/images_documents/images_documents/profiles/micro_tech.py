"""
Micro-Tech (Nanjing) Co., Ltd. (oem_id 1448) OemApiProfile -- Tier 1
(JSON search API), plain WordPress REST. Discovered live 2026-08-19:
us.mtmed.com/support redirects to us.mtmed.com/support/, a standard
WordPress site (no Coveo/Algolia/custom search layer found).

## Confirmed live -- the real search endpoint is WordPress core's own
## `wp/v2/media` REST route, filtered to PDFs

    GET https://us.mtmed.com/wp-json/wp/v2/media
        ?search=<term>&media_type=application&per_page=N
    -> [{"title": {"rendered": "..."}, "source_url": "https://...pdf", ...}]

No auth needed -- public by default, same shape as profiles/baylis_medtech.py.
260 total PDF attachments confirmed live (`X-WP-Total` header).

## `search` matches the WordPress attachment title (filename-derived),
## which carries only the bare product *family* name, not the catalog's
## full marketing model_name

Confirmed live: `search=<catalog model_name verbatim>` (e.g. "Tracheal
Stent System", "SureTrac(TM) Elastic Traction System") returns zero hits
almost every time -- but `search=<leading brand word only>` ("SureTrac",
"eyeMAX") reliably finds real, on-target IFU/instruction PDFs
("SureTracElasticTractionSystem_MPW63000 Rev. 4", "eyeMax MPW63200 Rev.
2 FNL"). Same fix as profiles/atos_medical.py's `_candidate_terms`:
strip (TM)/(R) glyphs, then try the leading 1-2 real words of model_name
before the full string. Because a bare 1-2 word family name can't prove
the exact catalog SKU on its own (Micro-Tech's real docs are one PDF per
product *family*, covering several catalog model_numbers each), a
family-word hit is staged "medium" confidence; only a match on the
catalog's own (highly specific) model_number string is "high".

Real-sample validation (2026-08-19, 15 devices from
catalog.device_details oem_id=1448): 5/15 devices matched >=1 real PDF.
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [1448]  # Micro-Tech (Nanjing) Co., Ltd.
OUT_PATH = confirmed_matches_path("micro_tech")

MEDIA_URL = "https://us.mtmed.com/wp-json/wp/v2/media"
PER_PAGE = 20
REQUEST_TIMEOUT = 15

GENERIC_TOKENS = {
    "the", "system", "systems", "device", "single", "use", "disposable",
    "digital", "kit", "pb", "tm", "of", "with", "for",
}


def _clean(s):
    return re.sub(r"[®™()]", " ", s or "")


def _candidate_terms(model_number, model_name):
    """Leading 1-2 real words of model_name (see module docstring),
    tried longest-first, then the full model_name, then model_number as
    a last resort."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", _clean(model_name))
             if w.lower() not in GENERIC_TOKENS]
    terms = []
    if len(words) >= 2:
        terms.append(" ".join(words[:2]))
    # A single leading word is only a safe search term when it's long
    # enough to be a real distinguishing product name -- confirmed live
    # a short word like "MT" (from catalog model_name "MT") matches
    # unrelated documents (Biopsy Forceps, Injection Needle, ...) purely
    # by 2-letter substring luck.
    if words and len(words[0]) >= 4:
        terms.append(words[0])
    if model_name and model_name.strip() and model_name.strip() not in terms:
        terms.append(model_name.strip())
    if model_number and model_number.strip() and model_number.strip() not in terms:
        terms.append(model_number.strip())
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
    """"high" only when the catalog's own model_number matched verbatim
    -- a bare family-word hit (the common case here, see module
    docstring) is "medium" since one family PDF covers many catalog
    SKUs and can't verify the exact one."""
    title = (r.get("title") or {}).get("rendered") or ""
    if not (norm_term and len(norm_term) >= 4 and norm_term in normalize(title)):
        return None
    term_is_identifier = bool(term) and any(ch.isdigit() for ch in term) and len(term) >= 6
    if term_is_identifier:
        return "title", title  # high (default)
    return "title", title, "medium"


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
    name="micro_tech",
    oem_ids=OEM_IDS,
    out_path=OUT_PATH,
    candidate_terms=_candidate_terms,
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
    classification_method="micro_tech_wp_media_search",
    default_s3_prefix="micro_tech",
)
