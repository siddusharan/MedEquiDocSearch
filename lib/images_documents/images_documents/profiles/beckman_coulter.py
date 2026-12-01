"""
Beckman Coulter, Inc. (Danaher) (oem_id 11686) OemApiProfile -- Tier 1
(JSON search API). Discovered live 2026-08-31, starting from the
user-supplied evidence URL, beckman.com/support -- that apex domain is
Cloudflare-challenge-gated for a plain HTTP client (confirmed live: a
plain requests.Session with a standard browser UA gets a "Just a
moment..." challenge page, HTTP 403 every time -- per this project's hard
"no bot evasion" rule, that domain is out of scope). The real, working
support site turned out to be a different domain entirely --
www.beckmancoulter.com/support -- which loads fine for a plain HTTP
client and is a Coveo-for-Sitecore integration (the Coveo-flagged shape
this OEM entry was called out for), same general family as
profiles/philips.py's Coveo Headless integration but the older,
Sitecore-proxied classic Coveo Search REST API instead.

## What was found (confirmed live 2026-08-31)

    POST https://www.beckmancoulter.com/coveo/rest/search
    Body: {"q": <term>, "aq": '@filetype=="pdf" AND @td_languagecodes=="en"',
           "numberOfResults": 30}

Confirmed live with a plain, cookie-less `requests.Session()` -- no
token/auth needed for anonymous search (there's also a same-origin
`/coveo/rest/token` endpoint that hands out an anonymous "queryExecutor"
JWT, but the search endpoint answers real results even without it being
attached, so this profile doesn't bother acquiring one). Results carry
Beckman's own `td_*` field family (td_id, td_documentnumber,
td_languagecodes, td_product, ...) rather than Philips' `ps_*` fields --
different Coveo integration, different field prefix, but the same
overall "vendor proxies Coveo through its own domain" shape.

Real documents are downloaded through a **second**, separate same-origin
endpoint -- NOT the `uri`/`clickUri` field in the search result (that
points at `techdocs-search-api.beccloud.com/.../file`, which is
API-Gateway-auth-gated and 403s with `MissingAuthenticationTokenException`
for a plain request, confirmed live). The real, working download URL is
built from two of the result's own raw fields instead:

    GET https://www.beckmancoulter.com/download/file/{td_id}/{td_documentnumber}?type=pdf

Confirmed live: this returns a real 200 with a real PDF body for most
documents. Some of Beckman's own catalog entries are misfiled internally
(confirmed live: two SOP documents that Coveo's own metadata calls
`sysfiletype: "pdf"` actually download as a Word `.doc` and an `.chm`
help file respectively, not PDFs at all) -- `download_pdf`'s existing
magic-byte check naturally rejects those as `download_failed`, same
handling this project already gives Philips' occasional `.zip` IFU
packages; nothing special is done here to route around it.

## The real matching problem

Both of this OEM's 2 catalog devices carry Beckman's own "Dx<letter>
<number>" family/model code embedded in their marketing model_name
("UniCel DxI 800" -> DxI 800, "DxH 900 Hematology Analyzer" -> DxH 900) --
a real, specific identifier, not a generic family word like Philips'
"Affiniti" problem. `_candidate_terms` extracts that exact "Dx<letters>
<digits>" token via regex rather than searching the full marketing
model_name verbatim, because Beckman's document titles are almost always
phrased with that short code ("UniCel DxI 800", "SOP_DxH 900 (unlocked)")
and the full model_name's extra marketing words ("Hematology Analyzer",
"UniCel", "Coulter Cellular Analysis System") add nothing but noise --
confirmed live, searching q="DxI 800" already puts the real
DxI-800-specific documents at the top, no extra stripping needed beyond
the regex.

Because that extracted code is a real, specific catalog identifier
(carries a digit, >=6 normalized chars), a literal substring match on it
is "high" confidence by this project's usual `confidence_for` scoring --
unlike Philips' bare family-word match, there's no unverifiable
version-number gap here: "DxI 800" appearing in a document title really
does mean that document is about the DxI 800, not some other tier in the
family. `MAX_MATCHES_PER_DEVICE=10` (the usual default, not Philips'
tightened 2) since there's no risk of flooding one device with dozens of
unrelated historical software-release documents the way Philips' bare
family word could.
"""
import re

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

# 9868 added 2026-09-21: also "Beckman Coulter, Inc." in catalog.oem_details
# (a second legal-entity/import row for the same real company, per this
# project's known duplicate-oem_id pattern) -- oem_tier_scout.py flagged it
# separately against the same beckman.com/Coveo fingerprint that led to
# this profile in the first place. Same real vendor, same site, same
# Coveo mechanics -- no new investigation needed.
OEM_ID = 11686  # Beckman Coulter, Inc. (Danaher)
OEM_IDS = [OEM_ID, 9868]
API_URL = "https://www.beckmancoulter.com/coveo/rest/search"
DOWNLOAD_URL_TMPL = "https://www.beckmancoulter.com/download/file/{td_id}/{td_documentnumber}?type=pdf"
OUT_PATH = confirmed_matches_path("beckman_coulter")
NUMBER_OF_RESULTS = 30
REQUEST_TIMEOUT = 15
S3_PREFIX = "beckman_coulter"

# Beckman's own short product-family code, e.g. "DxI 800", "DxH 900",
# "DxA 5000" -- confirmed live this is the real, specific term Beckman's
# own document titles are phrased around (see module docstring). Matches
# "Dx" + one or more letters + optional space + digits.
_DX_CODE_RE = re.compile(r"Dx[A-Za-z]+\s?\d+", re.IGNORECASE)


def _candidate_terms(model_number, model_name):
    """Extracts the "Dx<letters> <digits>" family code from model_name if
    present (the real, specific term Beckman's own documents are titled
    around -- see module docstring); falls back to the raw model_number
    if no such code is found, so a future Beckman device without that
    naming convention still gets a search attempt rather than none."""
    terms = []
    match = _DX_CODE_RE.search(model_name or "")
    if match:
        terms.append(re.sub(r"\s+", " ", match.group(0)).strip())
    if model_number and model_number.strip() and model_number.strip() not in terms:
        terms.append(model_number.strip())
    return terms


def _search_term(session, term):
    """One request per term. English-only, PDF-only filetype filter
    applied server-side via `aq` (confirmed live this field/value
    combination is real and narrows results correctly -- see module
    docstring); default relevancy sort, no extra pagination needed since
    a "Dx<letters> <digits>" term reliably puts the real matches at/near
    the top of a 30-result page."""
    body = {
        "q": term,
        "aq": '@filetype=="pdf" AND @td_languagecodes=="en"',
        "numberOfResults": NUMBER_OF_RESULTS,
    }
    try:
        resp = session.post(API_URL, json=body, timeout=REQUEST_TIMEOUT)
        data = resp.json()
    except Exception:
        return
    for r in data.get("results", []):
        yield r


def _match_result(norm_term, r, term=None):
    """Plain substring match of the extracted "Dx<letters> <digits>"
    code (or, rarely, the raw model_number) against the document title.
    Always "high" confidence when it hits -- see module docstring for why
    this differs from Philips' bare-family-word "medium" case: the
    extracted code here is a real, specific catalog identifier, not a
    generic product-family word."""
    title = r.get("title") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title
    return None


def _doc_id(r):
    raw = r.get("raw", {})
    return raw.get("permanentid") or r.get("uniqueId")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw", {})
    return {
        "td_id": raw.get("td_id"),
        "td_documentnumber": raw.get("td_documentnumber"),
        "td_type": raw.get("td_type"),
        "td_product": raw.get("td_product"),
        "td_languagecodes": raw.get("td_languagecodes"),
    }


def _build_source_url(m):
    if m.get("td_id") and m.get("td_documentnumber"):
        return DOWNLOAD_URL_TMPL.format(td_id=m["td_id"], td_documentnumber=m["td_documentnumber"])
    return None


def _download(m, session):
    url = _build_source_url(m)
    if not url:
        return None
    return download_pdf(url, session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=_build_source_url(m) or "", title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['td_id']}_{m['td_documentnumber']}.pdf"


PROFILE = OemApiProfile(
    name="beckman_coulter",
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
    classification_method="beckman_coulter_coveo_sitecore_search",
    default_s3_prefix=S3_PREFIX,
)
