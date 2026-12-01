"""
Dentsply Sirona OemApiProfile -- Tier 1 (JSON search API), Coveo.
Covers both scout-flagged oem_ids that share dentsplysirona.com and the
same Coveo organization/search-hub, verified live 2026-08-19 (same
"one family, one profile" convention as profiles/baxter.py's 15-oem_id
Baxter/Hillrom/Welch Allyn family):

    8157  DENTSPLY INTERNATIONAL INC.
    6955  DENTSPLY SIRONA ORTHODONTICS INC.

## What was found (confirmed live 2026-08-19)

www.dentsplysirona.com is an Adobe AEM storefront whose global config
(inline JSON on every page) exposes the Coveo organization id directly:

    "organizationId":"dentsplyinternationalproduction11rbzk734"

Unlike Smith & Nephew (profiles/smith_nephew.py) or Philips
(profiles/philips.py), this site runs a *dedicated* "Download center"
Coveo search hub -- not the general marketing-site index -- reached via
the site's own AEM servlet, which returns a short-lived search token
scoped to that hub:

    POST https://www.dentsplysirona.com/services/dentsply/coveo/searchkey
         ?pageType=download-center
    Body: {"userIds":[{"name":"anonymous","provider":"Email Security Provider","type":"User"}]}
    -> {"token": "<JWT, searchHub=download-center, ~24h validity>"}

...then queried directly against Coveo Cloud:

    POST https://platform.cloud.coveo.com/rest/search/v2
         ?organizationId=dentsplyinternationalproduction11rbzk734
    Authorization: Bearer <token>
    Body: {"q": "<term>", "searchHub": "download-center", "numberOfResults": N}

Same short-lived-credential shape as profiles/sterngold.py's Algolia
secured key / profiles/smith_nephew.py's Coveo token -- a public,
anonymous, front-end-only token, refetched on 401/403.

## Real matching (confirmed live 2026-08-19)

Unlike Smith & Nephew's general corporate index, this "download-center"
hub genuinely is a document library -- titles are real filenames
("END-IFU-SmartLite-Pro-EndoActivator-Multilingual-2026-06.pdf",
"Directions for Use - Essix ACE Plastic", "0280-MCS-0050_Coballoy-19X25-
Blue.pdf"), and a plain substring match on the catalog's own model_name
(no family-word stripping needed here, unlike Philips/S&N) finds real
IFU/SDS/DoC/Directions-for-Use documents directly. `_candidate_terms`
below always tries model_name as well as model_number, unlike
oem_api_search's shared default (which gates every term on
looks_like_identifier -- requiring a digit) -- confirmed live real hits
here mostly come from digit-less brand names ("Coballoy", "Essix ACE",
"Ovation"), so that default would silently drop almost every real match.
Real-sample validation (15 random devices per oem_id, 2026-08-19): 5/15
(oem 8157) and 6/15 (oem 6955) got a real title-substring match on
model_number or model_name; a `--limit 10` live Stage 1 run afterward
(2026-08-19) confirmed 6/10 devices with 17 total real document matches
(brochures + DFU/IFU PDFs, e.g. "ORT-DFU-Ovation-S-DFU-0128.pdf").
`match_result` still returns only "medium" (never "high"): a title
substring match here proves the product family/name is referenced in the
document title, not that this exact catalog row's SKU is the one the
document covers (many hits are chemistry/consumable SDS or general
DoC/brochure documents shared across a product line, not per-unit IFUs).
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [8157, 6955]  # DENTSPLY INTERNATIONAL INC. / DENTSPLY SIRONA ORTHODONTICS INC.
OUT_PATH = confirmed_matches_path("dentsply")

TOKEN_URL = "https://www.dentsplysirona.com/services/dentsply/coveo/searchkey?pageType=download-center"
TOKEN_BODY = {"userIds": [{"name": "anonymous", "provider": "Email Security Provider", "type": "User"}]}
SEARCH_URL = "https://platform.cloud.coveo.com/rest/search/v2?organizationId=dentsplyinternationalproduction11rbzk734"
SEARCH_HUB = "download-center"
NUMBER_OF_RESULTS = 15

_token = None


def _candidate_terms(model_number, model_name):
    """Confirmed live: real hits here come from *brand/product-name*
    terms ("Coballoy", "Essix ACE", "digit Power Dispenser"), most of
    which carry no digit at all -- oem_api_search's own default
    candidate_terms() (shared by Baxter/Siemens) gates every term on
    looks_like_identifier() (requires a digit), which would silently
    drop almost every real match here. Tries both raw catalog fields
    unconditionally instead, same as this project's non-identifier-gated
    profiles (e.g. profiles/sterngold.py's SKU + product_name terms)."""
    terms = []
    for val in (model_number, model_name):
        if val and val.strip() and len(re.sub(r"[^a-z0-9]", "", val.lower())) >= 3 and val not in terms:
            terms.append(val.strip())
    return terms


def _ensure_token(session, force_refresh=False):
    global _token
    if _token is not None and not force_refresh:
        return _token
    resp = session.post(TOKEN_URL, headers={**common_config.SHARED_HTTP_HEADERS,
                                             "Content-Type": "application/json"},
                         json=TOKEN_BODY, timeout=15)
    resp.raise_for_status()
    _token = resp.json()["token"]
    return _token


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
    """Plain substring match on title -- see module docstring for why
    this is genuinely a document-titled index (unlike Smith & Nephew's
    general corporate one), but still capped at "medium": a title
    referencing the product name doesn't prove the exact catalog SKU is
    covered (many docs are shared chemistry/SDS/DoC across a product
    line)."""
    title = r.get("title") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title, "medium"
    return None


def _doc_id(r):
    return r.get("uniqueId") or r.get("raw", {}).get("permanentid")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw", {})
    return {
        "uri": r.get("clickUri") or r.get("uri"),
        "filetype": raw.get("filetype"),
    }


def _build_source_url(m):
    return m["uri"]


def _download(m, session):
    return download_pdf(m["uri"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    title_lower = (m.get("title") or "").lower()
    if "ifu" in title_lower or "instruction" in title_lower or "direction" in title_lower:
        return "IFU"
    result = classify_document(url=m["uri"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="dentsply",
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
    classification_method="dentsply_coveo_download_center_search",
    default_s3_prefix="dentsply",
)
