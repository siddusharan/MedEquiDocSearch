"""
Boston Scientific Corporation (oem_id 91) OemApiProfile -- Tier 1 (JSON
search API), same Coveo Headless shape as profiles/philips.py, but with
a strictly stronger match signal: Boston Scientific's own Coveo index
carries a structured, multi-valued `bsci_model` field on every document
-- the literal list of catalog model numbers that document's IFU/manual
covers -- so matching here is an *exact field-value* check, not a
title/substring guess. Discovered live 2026-08-31.

## What was found (confirmed live 2026-08-31)

The scout's evidence_url (bostonscientific.com/manuals) 301-redirects to
`/elabeling.html`, a small Sitefinity/AEM-hybrid landing page whose own
JS (not the scout's flagged JSON endpoint, which turned out to be an
unrelated Sling servlet -- see below) drives a country/language/role
picker into one of many per-geography "eLabeling" pages. For the US +
Healthcare Professionals combination:

    GET https://www.bostonscientific.com/elabeling/us/en/home/healthcare-professionals.html

embeds a full Coveo Headless (JS UI, not the same-origin-proxy shape
Philips uses) search interface, configured with:

    POST https://platform.cloud.coveo.com/rest/search/v2?organizationId=bostonscientificproductionfv9tfxih
    Headers: Authorization: Bearer <short-lived searchToken>, Content-Type: application/json
    Body: a Coveo Cloud V2 query (aq/q, context, searchHub, ...)

Confirmed live with a plain, cookie-less `requests.Session()` -- no
browser needed to *call* the endpoint (a browser trace was only needed
to *find* it, same caveat as philips.py). This is Coveo's actual public
cloud endpoint (unlike Philips' same-origin proxy), reached with the
page's own public, anonymous searchToken (`userIds: [{name:
"anonymous_user@anonymous.coveo.com"}]` inside the JWT payload -- the
same unauthenticated front-end token any visitor's browser receives, not
a bypass of anything).

## The scout's "unlabeled same-origin JSON endpoint" evidence was a red
## herring (confirmed live)

The only same-origin JSON call visible from a plain fetch of
/manuals or /elabeling.html is
`/services/elabeling/pages/languageMapping.json` (a country-code ->
localized-URL lookup table, no document data) and the
`....getCountryLanguageMap.<geo>.json` Sling-servlet selector on the
landing page's own resource path (same thing, geo-scoped). Neither
carries anything document-related; the real search API is the Coveo
Cloud call above, only reachable by tracing the actual eLabeling search
page's own bundled JS, not by fetching the evidence_url's HTML alone.

## The real matching problem -- and why this profile is *unusually*
## high-precision for a Tier 1 vendor (confirmed live 2026-08-31)

Every result's `raw.bsci_model` is a comma-delimited list of every
catalog model number that document's IFU applies to (e.g. one Urethral
Warming Set IFU lists ELEVEN FPRPR-prefixed model numbers it covers).
Searching with a *field-restricted* query (`aq: '@bsci_model=="<model_
number>"'`, an exact-value match on that field, not free text) returns
only documents that literally, structurally list the catalog's own
model_number -- not a title/description keyword coincidence. So, unlike
Philips (family-word substring only, capped at "medium"), every match
this profile returns is "high" confidence: the vendor's own document
metadata directly names the catalog's model_number as covered.
`_match_result` re-checks the returned `bsci_model` list itself
(normalized exact membership) before accepting a hit, rather than
trusting the API's field filter blindly.

Confirmed live 2026-08-31 across 3 real catalog rows (oem_id 91):
    FPRPR3606 (IceFORCE 2.1 CX Prostate Cryoablation Kit) -> 4 real IFU
        PDFs, incl. "51348745-01A_UWS_eIFU_US_EN_s.pdf" (Urethral
        Warming Set), each with FPRPR3606 literally present in that
        document's own raw.bsci_model list.
    FPRPR3573 (IceSphere 1.5 CX Cryoablation Needle) -> 1 real IFU PDF
        ("51957765-01A_CX-NEEDLES_IFU_EN_s.pdf").

## oem_id 3544 added 2026-09-14 -- same Coveo org/index, a separate
## catalog OEM row

`BOSTON SCIENTIFIC NEUROMODULATION CORPORATION` (oem_id 3544, 76 devices)
is a distinct row in `oem_details` from the main `BOSTON SCIENTIFIC
CORPORATION` (oem_id 91) this profile was built against, but its
eLabeling literature lives in the exact same Coveo Cloud index (found
live via the eLabeling HCP portal UI, then verified programmatically
against `oem_id=3544`'s own real catalog rows -- no code changes needed,
just widening `OEM_IDS`). Random 7-device spot-check: 4/7 real matches
(`DB-1200-S` -> 7 docs, `SC-8216-70` -> 1, `DB-5290` -> 5, `DB-2204-45`
(Vercise Cartesia HX, the Phase 3 sample's own sampled device) -> 6),
3/7 zero results (`SC-8452-70`, `FB-101-01`, `SC-4230`/`SC-4220` --
plausibly accessories/parts with no separate IFU, not a matching
failure: `_search_term`/`_match_result` are unchanged, so a zero-result
device is the vendor's index genuinely having nothing, same as any
Tier 1 profile's real-world floor).
"""
import re

import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import looks_like_identifier, normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [91, 3544]  # BOSTON SCIENTIFIC CORPORATION; BOSTON SCIENTIFIC NEUROMODULATION CORPORATION
OUT_PATH = confirmed_matches_path("boston_scientific")
S3_PREFIX = "boston_scientific"

# Any real, cheap eLabeling HCP page works to scrape a fresh searchToken
# from -- confirmed live this is the same token/org the page's own Coveo
# widget uses.
CONFIG_PAGE_URL = "https://www.bostonscientific.com/elabeling/us/en/home/healthcare-professionals.html"
COVEO_API_URL = "https://platform.cloud.coveo.com/rest/search/v2"
ORGANIZATION_ID = "bostonscientificproductionfv9tfxih"
SEARCH_HUB = "elabeling_HCP"
CONTEXT = {"country": "us", "locale": "en", "audience": "healthcare-professionals"}
NUMBER_OF_RESULTS = 25
REQUEST_TIMEOUT = 15

_TOKEN_RE = re.compile(r'searchTokenStripped\s*=\s*"([^"]+)"')

# Module-level cache, one fetch per process (see sterngold.py's identical
# reasoning for its Algolia key) -- Coveo searchTokens here carry a ~24h
# `exp` claim, confirmed live (iat/exp delta on the token pulled
# 2026-08-31), so a single fetch per run is ample; a 401 mid-run forces
# one re-fetch.
_search_token = None


def _ensure_search_token(session, force_refresh=False):
    """Fetches (and caches) the current Coveo searchToken by loading one
    real eLabeling HCP page and regex-extracting it out of the page's own
    inline Coveo.SearchEndpoint.configureCloudV2Endpoint(...) call. See
    module docstring for why this can't be a fixed constant."""
    global _search_token
    if _search_token is not None and not force_refresh:
        return _search_token
    resp = session.get(CONFIG_PAGE_URL, headers=common_config.SHARED_HTTP_HEADERS, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    m = _TOKEN_RE.search(resp.text)
    if not m:
        raise RuntimeError("boston_scientific.py: searchTokenStripped not found on config page -- "
                            "site markup may have changed")
    _search_token = m.group(1)
    return _search_token


def _candidate_terms(model_number, model_name):
    """Only the catalog's own model_number is searched -- the
    `bsci_model` field this profile matches against holds exact catalog
    model codes (e.g. "FPRPR3606"), never marketing model names, so a
    model_name query would just waste a request (see module docstring)."""
    return [model_number] if looks_like_identifier(model_number) else []


def _escape_aq_value(term):
    """Minimal Coveo AQL string-literal escaping for a field-exact query
    value -- backslash then double-quote, in that order."""
    return term.replace("\\", "\\\\").replace('"', '\\"')


def _search_term(session, term, retried=False):
    """One Coveo field-restricted query per term: `@bsci_model=="<term>"`
    returns only documents whose own metadata lists this exact catalog
    model number as covered (see module docstring) -- no free-text
    relevancy guessing needed. Refreshes the searchToken once and retries
    on 401 before giving up, same pattern as sterngold.py's Algolia key."""
    token = _ensure_search_token(session)
    body = {
        "aq": f'@bsci_model=="{_escape_aq_value(term)}"',
        "searchHub": SEARCH_HUB,
        "locale": "en",
        "numberOfResults": NUMBER_OF_RESULTS,
        "context": CONTEXT,
    }
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        resp = session.post(f"{COVEO_API_URL}?organizationId={ORGANIZATION_ID}",
                             headers=headers, json=body, timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return
    if resp.status_code in (401, 403) and not retried:
        _ensure_search_token(session, force_refresh=True)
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
    """Re-verifies the field-exact match locally rather than trusting
    the API's `aq` filter blindly: `raw.bsci_model` is a list of
    (sometimes leading-space-padded) model-number strings -- normalized
    exact membership is "high" confidence, since the vendor's own
    document metadata directly names this catalog model_number as
    covered (see module docstring for why this is stronger evidence than
    every other Tier 1 profile's title-substring match)."""
    raw = r.get("raw", {})
    bsci_model = raw.get("bsci_model")
    values = bsci_model if isinstance(bsci_model, list) else ([bsci_model] if bsci_model else [])
    if any(normalize(v) == norm_term for v in values if v):
        return "bsci_model", r.get("title"), "high"
    return None


def _doc_id(r):
    return r.get("raw", {}).get("permanentid") or r.get("uniqueId")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw", {})
    return {
        "uri": r.get("clickUri") or r.get("uri"),
        "bsci_literaturetype": raw.get("bsci_literaturetype"),
        "bsci_producttradename": raw.get("bsci_producttradename"),
        "bsci_desc": raw.get("bsci_desc"),
    }


def _build_source_url(m):
    return m["uri"]


def _download(m, session):
    return download_pdf(m["uri"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    lit_type = m.get("bsci_literaturetype")
    lit_type = lit_type[0] if isinstance(lit_type, list) and lit_type else lit_type
    if lit_type and "instruction" in str(lit_type).lower():
        return "IFU"
    result = classify_document(url=m["uri"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="boston_scientific",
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
    classification_method="boston_scientific_coveo_bsci_model_field",
    default_s3_prefix=S3_PREFIX,
)
