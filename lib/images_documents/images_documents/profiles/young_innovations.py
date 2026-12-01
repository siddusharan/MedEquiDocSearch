"""
Young Innovations, Inc. (oem_ids 4005, 7085, 7511) OemApiProfile -- Tier 1
(JSON document API). Discovered live 2026-09-21 while investigating the
one-time-buy segment's oem_tier_scout.py "Algolia" hit on
younginnovations.com: that signal turned out to come from an unrelated
Algolia-powered *product* search widget elsewhere on the site, not the
document/resource listing -- the actual `/resources` page's document
search (`assets/scripts/sections/resource-filter.js`) calls the site's
own first-party JSON endpoint instead, found by reading that script's
`fetch(...)` calls.

## Confirmed live (2026-09-21)

    GET https://younginnovations.com/api/json/resource

returns the ENTIRE resource library in one unauthenticated response (124
items when checked) -- no search term, no pagination, no auth. Each
record carries `field_sku` as a literal comma-separated SKU list (e.g.
"296876, 296877, 296878, 296879"), so matching is an exact-SKU membership
test, not a text search -- the strongest possible identifier match this
codebase does. `field_file_url` is (unusually) a raw HTML snippet
containing the real `<a href="...pdf">` link, not a plain URL field --
extracted with a regex rather than treated as a URL directly.

Fetched once per process and cached (`_RESOURCE_CACHE`) since the whole
library is small and identical for every device -- `search_term` ignores
its own `term` argument's search semantics entirely and just filters the
cached list by exact SKU membership, reusing the generic Tier 1 engine's
per-device-candidate-term loop as an iteration mechanism rather than a
real search.
"""
import re

import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [4005, 7085, 7511]  # Young Innovations, Inc. -- 3 legal-entity rows, one real site
OUT_PATH = confirmed_matches_path("young_innovations")

RESOURCE_URL = "https://younginnovations.com/api/json/resource"
REQUEST_TIMEOUT = 20
# field_file_url has already passed through resp.json() by the time this
# regex sees it, so any \" / \/ JSON-string escaping is already decoded to
# plain " and / -- a real href never reaches here still backslash-escaped.
_HREF_RE = re.compile(r'href="([^"]+\.pdf)"')

_RESOURCE_CACHE = {"loaded": False, "items": []}


def _load_resources(session):
    if _RESOURCE_CACHE["loaded"]:
        return _RESOURCE_CACHE["items"]
    try:
        resp = session.get(RESOURCE_URL, headers=common_config.SHARED_HTTP_HEADERS, timeout=REQUEST_TIMEOUT)
        data = resp.json() if resp.status_code == 200 else []
    except (requests.RequestException, ValueError):
        data = []
    if not isinstance(data, list):
        data = []
    _RESOURCE_CACHE["items"] = data
    _RESOURCE_CACHE["loaded"] = True
    return data


def _candidate_terms(model_number, model_name):
    terms = []
    for t in (model_number, model_name):
        if t and t.strip():
            terms.append(t.strip())
    return terms


def _skus(r):
    return {s.strip().lower() for s in (r.get("field_sku") or "").split(",") if s.strip()}


def _pdf_url(r):
    m = _HREF_RE.search(r.get("field_file_url") or "")
    return m.group(1) if m else None


def _search_term(session, term):
    """Ignores `term`'s search semantics -- filters the cached full
    resource list to records whose field_sku exactly contains `term`
    (case-insensitive). See module docstring."""
    if not term:
        return
    needle = term.strip().lower()
    for r in _load_resources(session):
        if needle in _skus(r) and _pdf_url(r):
            yield r


def _match_result(norm_term, r, term=None):
    # search_term already did the exact-SKU gating -- any record reaching
    # here is a real match, always on the sku field.
    return "sku", r.get("field_sku")


def _doc_id(r):
    return (r.get("tid"), _pdf_url(r))


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    return {"source_url": _pdf_url(r), "resource_type": r.get("field_resource_type"),
            "brand": r.get("field_brand")}


def _build_source_url(m):
    return m["source_url"]


def _download(m, session):
    return download_pdf(m["source_url"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["source_url"], title=f"{m.get('resource_type', '')} {m['title']}")
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="young_innovations",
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
    classification_method="young_innovations_resource_api_sku_match",
    default_s3_prefix="young_innovations",
)
