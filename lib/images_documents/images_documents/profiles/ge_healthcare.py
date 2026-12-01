"""
GE Healthcare Finland Oy (oem_id 7112) OemApiProfile -- Tier 1 (JSON
search API), reference-only (Tier 3 override). Discovered live
2026-08-20, building directly on this repo's existing
scripts/cache_ge_docportal.py (a prior session's one-off bulk cache of
the same API, whose `stable_reference_url()` this profile reuses
verbatim by generalizing it into a per-device search rather than a full
bulk crawl).

The scout CSV flags GE's `api_platform` as "Algolia" (true of the
site-wide `gehealthcare.com` marketing search, confirmed live via the
same public InstantSearch pattern as profiles/coopersurgical.py/
profiles/solventum.py's rejection notes) -- but that marketing index is
NOT what this profile uses. GE's real device-document library lives
behind a separate, purpose-built docportal API (see
scripts/cache_ge_docportal.py's own docstring for how it was originally
found), and that API is what this profile searches.

## What was found (confirmed live)

    POST https://prod-api.gehealthcare.com/healthcare/api/docportal/v1/documents
    Headers: OAuth_ClientID: KgyoWVP4TkgJgdAvLpDy6v8NpykLQI7DSjxGE3mQvDQq3IYn
             Origin/Referer: https://www.gehealthcare.com(/en-us/support/manuals)
    Body: {"rows": N, "searchTerm": "<term>"}
    -> {"totalRows": N, "results": [{...}], "nextCursorMark": "..."}

Confirmed live 2026-08-20 with a plain, cookie-less `requests.Session()`
-- the `OAuth_ClientID` is a fixed, public front-end client id baked into
GE's own manuals-page JS bundle (same role as Philips' literal "Bearer
none"), not a bypass of anything; no browser/session bootstrap needed.
`searchTerm` genuinely narrows server-side (confirmed live: distinct
queries return different, small result sets, not the full 2900+ row
corpus scripts/cache_ge_docportal.py bulk-paginates through) -- this
profile uses it directly rather than pulling every document and filtering
client-side.

## The real matching signal: `productSystemName`, not just title
## (confirmed live 2026-08-20)

Each result carries `productSystemName`, a list of the exact GE product
families a document covers (e.g. `["MS CARESCAPE B450 v3", "MS CARESCAPE
B850  v3", ...]`, the "MS " prefix being GE's internal "Monitoring
Solutions" business-line tag). This is frequently the *real* match even
when the document's own `documentTitle` doesn't mention the device at all
-- e.g. searching "CARESCAPE B450" (device_details.model_name) surfaces
"Respiratory Modules General Service Manual, SW V3" as a top hit, whose
title alone says nothing about a B450, but whose productSystemName list
explicitly includes "MS CARESCAPE B450 v3". `match_result` therefore
checks productSystemName first (stripping the "MS " prefix before
normalizing) and only falls back to a plain title substring check.

Real-sample validation, 20 randomly chosen oem_id 7112 devices
(2026-08-20), searching each device's model_name verbatim: 12/20 produced
>=1 real match this way (CARESCAPE B450, CARESCAPE Canvas Smart Display,
CARESCAPE Canvas D19, CARESCAPE Canvas 1000, PORTRAIT (family term),
E-EEGX, ...); model_number alone was almost always a dead end (GE's
catalog SKUs like "BCH01"/"OXY-WMR-00"/"5897060" return zero rows -- not
indexed as searchable text -- confirmed live across the same sample), so
`_candidate_terms` tries model_name first and model_number only as a
low-value second attempt, same ordering rationale as
profiles/philips.py's family-word-first design (a different vendor, same
"the marketing name searches, the internal SKU mostly doesn't" shape).

## Why this profile is reference_only (Tier 3), not a real download

The search response never carries a resolvable file URL -- only
`fileDownloadId`, which GE's UI turns into a signed, ~24-48h CloudFront
link through a separate endpoint. Per this project's "no bot evasion"
rule, this profile does not attempt that exchange. Instead
`build_reference_url` reuses scripts/cache_ge_docportal.py's
`stable_reference_url()` technique verbatim: GE's own "Copy Link" URL
format, a base64-encoded `{"searchTerm": documentNumber, "languageName":
"English (EN)"}` appended to the public manuals page -- a link that never
expires and always resolves to GE's current, live version of the
document on GE's own site (confirmed live: re-running with the actual
`documentNumber` values found above reliably lands on the same document).
`process_match()` (see oem_api_profile.py's reference_only docstring)
stages that link as `source_url` and skips download/scan/upload
entirely, same as this repo's only other Tier 3 vendor precedent.
"""
import base64
import json
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [
    7112,   # GE Healthcare Finland Oy -- the oem_id originally flagged by the scout
    # 2026-09-21: 6 more GE-affiliated oem_details rows confirmed against
    # the one-time-buy segment's own oem_tier_scout.py "Algolia" hits (the
    # same red-herring marketing-search signal noted above) -- all share
    # gehealthcare.com and the corporate-wide docportal API this profile
    # already searches; no per-entity API difference, so no new
    # investigation needed, just wider oem_id scope.
    7103,   # GE Medical Systems (China) Co.,Ltd.
    7105,   # GE Healthcare GmbH
    7107,   # GE HEALTHCARE
    7109,   # GE MEDICAL SYSTEMS
    7115,   # GE HEALTHCARE(TIANJIN) COMPANY LIMITED
    7124,   # OEC MEDICAL SYSTEMS, INC.
    # 2026-09-22: 2 more, found via scripts/scout_never_scouted_one_time_buy.py
    # scouting OEMs never scouted before -- both real GE acquisitions, not
    # coincidental domain matches (verified against catalog.device_details
    # and each company's real history, same "check it's real before
    # trusting a domain resolution" discipline as the smith_nephew/
    # beckman_coulter/siemens additions):
    1667,   # BK MEDICAL APS -- GE Healthcare acquired BK Medical (ultrasound) in 2021;
            # catalog devices are real BK ultrasound transducers ("I13C3fx Transducer").
    8890,   # IMACTIS -- GE Healthcare acquired IMACTIS (CT-guided navigation) in 2021;
            # best_website already resolved to gehealthcare.com by this project's own
            # domain pipeline (family/parent-510k match), not a guess made here.
]
# catalog.oem_details has further real GE-affiliated OEM rows outside the
# one-time-buy segment (see scripts/cache_ge_docportal.py's own docstring)
# not yet added to this profile's scope.
OUT_PATH = confirmed_matches_path("ge_healthcare")

API_URL = "https://prod-api.gehealthcare.com/healthcare/api/docportal/v1/documents"
MANUALS_PAGE = "https://www.gehealthcare.com/en-us/support/manuals"
API_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Origin": "https://www.gehealthcare.com",
    "Referer": MANUALS_PAGE,
    "OAuth_ClientID": "KgyoWVP4TkgJgdAvLpDy6v8NpykLQI7DSjxGE3mQvDQq3IYn",
}
ROWS = 15

# GE's own typeDescription -> this project's classify_document taxonomy,
# same map scripts/cache_ge_docportal.py already uses for its bulk cache.
TYPE_MAP = {
    "Service Manual": "Service Manual",
    "Installation Manual": "Installation Guide",
    "User Manual": "User Manual",
    "Operation Manual": "User Manual",
}


def _candidate_terms(model_number, model_name):
    """model_name first -- confirmed live this is the term that actually
    returns rows (see module docstring); model_number second, since it
    rarely does but costs nothing extra to try."""
    terms = []
    if model_name and model_name.strip() and model_name.strip().upper() != "NA":
        terms.append(model_name.strip())
    if model_number and model_number.strip() and model_number.strip() != (model_name or "").strip():
        terms.append(model_number.strip())
    return terms


def _search_term(session, term):
    try:
        resp = session.post(API_URL, headers=API_HEADERS, json={"rows": ROWS, "searchTerm": term}, timeout=15)
    except requests.RequestException:
        return
    if resp.status_code != 200:
        return
    try:
        data = resp.json()
    except ValueError:
        return
    for r in data.get("results", []):
        yield r


def _norm_product_names(r):
    names = r.get("productSystemName") or []
    if isinstance(names, str):
        names = [names]
    # Strip GE's "MS "/"UL "/etc. business-line prefix before normalizing --
    # confirmed live these are consistently a short all-caps tag + space
    # ("MS CARESCAPE B450 v3", "UL Voluson Expert 22").
    return [normalize(re.sub(r"^[A-Z]{2,4}\s+", "", n)) for n in names]


def _match_result(norm_term, r, term=None):
    """"high" when the catalog's model_name (normalized) matches one of
    GE's own productSystemName tags -- see module docstring for why this
    is the real signal, stronger than title. "medium" for a plain title
    substring match with no productSystemName confirmation."""
    if not norm_term:
        return None
    if any(norm_term in n or n in norm_term for n in _norm_product_names(r) if n):
        return "productSystemName", ", ".join(r.get("productSystemName") or [])  # high (default)
    title = r.get("documentTitle") or ""
    if norm_term in normalize(title):
        return "documentTitle", title, "medium"
    return None


def _doc_id(r):
    return r.get("documentNumber") or r.get("id")


def _doc_title(r):
    return r.get("documentTitle")


def _extra_fields(r):
    return {
        "document_number": r.get("documentNumber"),
        "type_description": r.get("typeDescription"),
        "product_system_name": r.get("productSystemName"),
        "revision": r.get("revision"),
    }


def stable_reference_url(document_number):
    """GE's own "Copy Link" URL -- verbatim technique from
    scripts/cache_ge_docportal.py's stable_reference_url(). Never expires,
    always resolves to GE's current, live version of the document."""
    payload = json.dumps({"searchTerm": document_number, "languageName": "English (EN)"})
    encoded = base64.b64encode(payload.encode()).decode()
    return f"{MANUALS_PAGE}?search={encoded}"


def _build_reference_url(m):
    return stable_reference_url(m["document_number"])


def _classify(m):
    mapped = TYPE_MAP.get(m.get("type_description"))
    if mapped:
        return mapped
    result = classify_document(url=None, title=m.get("title"))
    return result[0] if result else None


PROFILE = OemApiProfile(
    name="ge_healthcare",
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
    classify=_classify,
    classification_method="ge_healthcare_docportal_reference_only",
    default_s3_prefix="ge_healthcare",
    reference_only=True,
    build_reference_url=_build_reference_url,
)
