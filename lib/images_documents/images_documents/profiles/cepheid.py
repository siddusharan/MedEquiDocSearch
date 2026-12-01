"""
Cepheid (oem_id 11592) OemApiProfile -- Tier 1 (JSON search API), Coveo.
Discovered live 2026-08-20 starting from cepheid.com/support (redirects
to www.cepheid.com/global-support.html, a plain AEM page, no Cloudflare
challenge gating this endpoint).

## What was found (confirmed live)

The support page ships a Coveo Atomic embed (`<atomic-search-interface>`)
whose init script inlines a fresh, server-generated search token directly
in the page HTML -- not a separate token endpoint like Smith & Nephew's
`/coveo/rest/token`:

    <script>
      const searchToken = {"token": "<JWT, 24h validity (iat/exp confirmed
                                       live, same delta both times pulled),
                                       queryExecutor role>"};
      await searchInterface.initialize({
        accessToken: searchToken.token,
        organizationId: 'cepheidproduction1rpwbocvq',
        searchHub: 'Cepheid.com Search Hub',
      });
    </script>

...queried directly against Coveo Cloud (US platform host, confirmed live
-- `platform-eu`/`platform-au`/`platform-ca` all 400 for this org):

    POST https://platform.cloud.coveo.com/rest/search/v2
         ?organizationId=cepheidproduction1rpwbocvq
    Authorization: Bearer <token>
    Body: {"q": "<term>", "searchHub": "Cepheid.com Search Hub", "numberOfResults": N}

`_ensure_token()` re-scrapes the support page for a fresh token per
process (and on 401/403), same fetch-once-per-process shape as every
other short-lived-credential profile in this project (sterngold,
smith_nephew).

## A genuinely dedicated document index (confirmed live 2026-08-20) --
## unlike Smith & Nephew's whole-corporate-site Coveo index

This org's search pipeline ("Cepheid.com Site and Document Search
Pipeline") returns results whose `raw.source` is literally "Documents &
Resources" (a GenericRestCrawler connector over Cepheid's DAM, distinct
from the site's marketing pages) -- and, critically, each document result
carries `raw.ce_systemcompatibility`, Cepheid's own per-document tag of
which assay/instrument families that document actually covers (e.g.
`["GeneXpert® Xpress"]`), plus `raw.ce_resourcetype` (a real doc-type
facet: "User Guide", "Service Manual", "IFU", ...). This is a strong,
vendor-supplied verification field, not just a title substring -- same
role as `productSystemName` in profiles/ge_healthcare.py's GE docportal.

Real-sample validation, 20 randomly chosen oem_id 11592 devices
(2026-08-20): searching each device's full `model_name` verbatim (no
family-word stripping needed -- Cepheid's model names are already
specific two/three-word assay names like "Xpert GBS", "Xpert Carba-R",
not generic marketing copy) against this index, restricted to
`raw.source == "Documents & Resources"` and `raw.filetype == "pdf"`:
14/20 produced a real, relevant document (Xpert EV, Xpert GBS, Xpert
Flu/RSV family, Xpert Xpress Strep A, Xpert SA Nasal Complete, Xpert
CT/NG, Xpert MRSA NxG, Xpert BCR-ABL Ultra, Xpert C. difficile family,
Xpert Carba-R, Xpert HemosIL FII & FV, GeneXpert Infinity System, ...).
Downloads confirmed live as real PDFs served directly from
cepheid.widen.net (Widen DAM CDN, no auth/gating).

## Confidence tiers

"high" when the catalog's `model_name` (normalized) appears in
`raw.ce_systemcompatibility` -- Cepheid's own document-to-product tag, the
strongest signal available, same tier as a Baxter/Siemens API-native
identifier match. "medium" when it only matches by title substring (the
document is clearly Cepheid's and clearly PDF, but the systemcompatibility
tag didn't confirm the specific device) -- covers the small number of
results (e.g. the Infinity System reference guide) where
ce_systemcompatibility is absent or doesn't literally echo the catalog
model_name. Never claims a match on `raw.filetype` other than "pdf" --
Coveo's relevancy engine returns loosely-related HTML pages too (e.g. a
bare model_number term matches unrelated assay pages by keyword overlap,
not substring), so those are silently skipped rather than staged.
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [11592]  # Cepheid -- only oem_id in catalog.oem_details flagged by the scout
OUT_PATH = confirmed_matches_path("cepheid")

SUPPORT_PAGE_URL = "https://www.cepheid.com/global-support.html"
SEARCH_URL = "https://platform.cloud.coveo.com/rest/search/v2?organizationId=cepheidproduction1rpwbocvq"
SEARCH_HUB = "Cepheid.com Search Hub"
NUMBER_OF_RESULTS = 15
TOKEN_RE = re.compile(r'"token"\s*:\s*"([^"]+)"')

# Module-level cache, same one-fetch-per-process shape as
# profiles/smith_nephew.py's _token -- refetched on 401/403.
_token = None


def _ensure_token(session, force_refresh=False):
    global _token
    if _token is not None and not force_refresh:
        return _token
    resp = session.get(SUPPORT_PAGE_URL, headers=common_config.SHARED_HTTP_HEADERS, timeout=15)
    resp.raise_for_status()
    m = TOKEN_RE.search(resp.text)
    if not m:
        raise RuntimeError("cepheid: search token not found in support page HTML")
    _token = m.group(1)
    return _token


def _candidate_terms(model_number, model_name):
    """Full model_name first (confirmed live it's already specific enough
    to search directly -- see module docstring, no family-word stripping
    needed the way Philips/Smith & Nephew require), then model_number as
    a second attempt. Overrides oem_api_search's default candidate_terms,
    which requires a digit in the term (`looks_like_identifier`) and would
    skip most Cepheid model_names entirely (e.g. "Xpert GBS")."""
    terms = []
    if model_name and model_name.strip():
        terms.append(model_name.strip())
    if model_number and model_number.strip() and model_number.strip() != (model_name or "").strip():
        terms.append(model_number.strip())
    return terms


def _search_term(session, term, retried=False):
    token = _ensure_token(session)
    body = {"q": term, "searchHub": SEARCH_HUB, "numberOfResults": NUMBER_OF_RESULTS}
    try:
        resp = session.post(SEARCH_URL, headers={"Authorization": f"Bearer {token}",
                                                   "Content-Type": "application/json"},
                             json=body, timeout=15)
    except requests.RequestException:
        return
    if resp.status_code in (401, 403) and not retried:
        _ensure_token(session, force_refresh=True)
        yield from _search_term(session, term, retried=True)
        return
    if resp.status_code != 200:
        return
    try:
        data = resp.json()
    except ValueError:
        return
    for r in data.get("results", []):
        yield r


def _match_result(norm_term, r, term=None):
    """Only a real PDF from the dedicated "Documents & Resources" source
    counts -- see module docstring. "high" when Cepheid's own
    ce_systemcompatibility tag echoes the catalog model_name; "medium" for
    a plain title substring match on an otherwise-qualifying document."""
    raw = r.get("raw") or {}
    if raw.get("filetype") != "pdf" or raw.get("source") != "Documents & Resources":
        return None
    if not norm_term:
        return None
    title = r.get("title") or ""
    compat = raw.get("ce_systemcompatibility") or []
    if isinstance(compat, str):
        compat = [compat]
    if any(norm_term in normalize(c) for c in compat):
        return "ce_systemcompatibility", ", ".join(compat)  # high (default)
    if norm_term in normalize(title):
        return "title", title, "medium"
    return None


def _doc_id(r):
    raw = r.get("raw") or {}
    return raw.get("permanentid") or r.get("uniqueId")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw") or {}
    compat = raw.get("ce_systemcompatibility") or []
    if isinstance(compat, str):
        compat = [compat]
    return {
        "uri": r.get("clickUri") or r.get("uri"),
        "ce_resourcetype": (raw.get("ce_resourcetype") or [None])[0]
        if isinstance(raw.get("ce_resourcetype"), list) else raw.get("ce_resourcetype"),
        "ce_systemcompatibility": compat,
    }


# Cepheid's own ce_resourcetype facet -> this project's taxonomy, same
# "map where unambiguous, fall through to classify_document" pattern as
# profiles/philips.py's PHILIPS_DOC_TYPE_MAP.
CEPHEID_DOC_TYPE_MAP = {
    "Instructions for Use": "IFU",
    "IFU": "IFU",
    "Package Insert": "IFU",
    "User Guide": "User Manual",
    "Service Manual": "Service Manual",
    "Installation Guide": "Installation Guide",
    "Quick Reference": "Specification Sheet",
    "Technical Bulletin": "Specification Sheet",
    "Declaration of Conformity": "Compliance Certificate",
}


def _build_source_url(m):
    return m["uri"]


def _download(m, session):
    return download_pdf(m["uri"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    mapped = CEPHEID_DOC_TYPE_MAP.get(m.get("ce_resourcetype"))
    if mapped:
        return mapped
    result = classify_document(url=m["uri"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="cepheid",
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
    classification_method="cepheid_coveo_documents_resources_search",
    default_s3_prefix="cepheid",
)
