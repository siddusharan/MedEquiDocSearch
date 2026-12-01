"""
Philips Healthcare OemApiProfile -- Tier 1 (JSON search API). Discovered
live 2026-08-13 starting from the user-supplied resource-center URL
(usa.philips.com/healthcare/support/resource-center/results, filtered to
"Instruction for Use" + English), by watching the page's real network
traffic (a client-side Next.js app, no server-rendered results -- see
this module's design notes below for why a browser trace was needed
where plain curl/requests weren't enough to *find* the endpoint, even
though the endpoint itself needs no browser to *call*).

## What was found (confirmed live)

The search box is powered by Coveo, called through Philips' own domain
(not directly against Coveo's cloud API) at:
    POST https://www.usa.philips.com/healthcare/coveo?organizationId=none
    Headers: Content-Type: application/json, Authorization: "Bearer none"
    Body: a Coveo Headless v3 query (q, facets, sortCriteria, ...)

Confirmed live with a plain, cookie-less `requests.Session()` (no
browser, no session bootstrap, no auth token beyond the literal string
"none") -- this works despite Cloudflare's challenge-platform scripts
loading elsewhere on the domain; that protection is not gating this
specific data endpoint. Per this project's hard "no bot evasion" rule,
this profile relies on that as-observed, unprotected behavior and does
nothing to work around Cloudflare if that ever changes -- if this stops
returning 200s for plain requests, that's a signal to stop, not to add
evasion.

## The real matching problem (confirmed live) -- and why this profile
## searches on a stripped family word and never claims "high" confidence
## from a name-only match

Philips titles its Instruction for Use documents by product family +
**software/release version** ("Affiniti 14.0", "Affiniti 11.0", "EPIQ
Elite R14.0.x", ...), not by the catalog's marketing model name
("Affiniti 50", device_details.model_number "795118"). Two separate
precision problems, confirmed live, each needing a different fix:

1. **Searching the full model_name finds nothing, even by relevancy.**
   q="Affiniti 50 Diagnostic Ultrasound System" (model_name verbatim)
   returns PercuNav/UroNav/disinfectant-table results even at
   sortCriteria=relevancy -- the generic suffix words ("Diagnostic
   Ultrasound System", shared by hundreds of unrelated documents) dilute
   the query so much the real "Affiniti X.X" documents don't appear in
   the top 50 results at all, by either relevancy or recency. Fix:
   `_family_word()` strips the model_name down to just its leading,
   non-generic brand word ("Affiniti") before searching -- confirmed
   live this puts the real family documents at the very top of relevancy
   results (q="Affiniti" -> "Affiniti 14.0", "Affiniti 11.0", "Affiniti
   9.0", ... as the first several hits).

2. **A family-word search can never prove the exact device**, only the
   product family. Even when q="Affiniti" hits "Affiniti 14.0" via a
   literal substring match on title (which would normally be Baxter's
   "high confidence, API already narrowed it" case), that's misleading
   here -- "Affiniti 14.0" is a specific software release that has no
   verifiable link back to which exact device row ("Affiniti 50" vs
   "Affiniti 70") the catalog meant, since the catalog's model tier
   number and Philips' software version number are two unrelated
   numbering schemes. So: `match_result` only ever returns "high" when
   the *catalog's own model_number* (a real, specific identifier, not
   the stripped family word) is what matched -- rare in practice, since
   model_numbers mostly return zero results here, but a real signal when
   it happens. Every family-word match, substring or token-overlap
   alike, is staged "medium" -- a human reviewing `device_asset_staging`
   can tell "verified" apart from "right family, unverified version" at
   a glance. Capped at MAX_MATCHES_PER_DEVICE=2 (tighter than the usual
   10) so one device doesn't get flooded with every historical release.
"""
import re
from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

API_URL = "https://www.usa.philips.com/healthcare/coveo?organizationId=none"
API_HEADERS = {"Content-Type": "application/json", "Authorization": "Bearer none"}
OUT_PATH = confirmed_matches_path("philips")
NUMBER_OF_RESULTS = 50
REQUEST_TIMEOUT = 15
S3_PREFIX = "philips"

# Confirmed live 2026-08-12 via catalog.oem_details -- every OEM whose
# name starts with/contains "Philips" (24 entries). Included as-is,
# without individually live-verifying each one has real coverage in this
# specific resource-center's IFU corpus (unlike Baxter's confirmed
# Trumpf-brand exclusion) -- a zero-match OEM here just yields zero
# matches, no error, so this is a reasonable starting scope rather than
# a precision risk. Worth revisiting if a future run shows some of these
# (e.g. the two Respironics/oral-healthcare entries, which may have
# their own separate support sites) are consistently empty.
PHILIPS_OEM_IDS = [
    3522,   # Philips Ultrasound LLC
    3523,   # Philips Medizin Systeme Böblingen GmbH
    3530,   # Philips Ds North America LLC
    3527,   # Philips Medical Systems DMC GmbH
    3524,   # Philips Medical Systems Nederland B.V.
    3528,   # Philips Medical Systems Hsg
    6868,   # Philips Image Guided Therapy Corporation
    3526,   # PHILIPS ELECTRONICS NORTH AMERICA CORPORATION
    9061,   # Philips Consumer Lifestyle B.V.
    11689,  # Philips Healthcare
    3532,   # Philips Healthcare (Suzhou) Co., Ltd.
    3233,   # Philips North America LLC
    3534,   # Philips Oy
    3535,   # Philips Medical Systems (Cleveland), Inc.
    11641,  # PHILIPS MEDICAL SYSTEMS
    3538,   # Philips Healthcare Informatics, Inc.
    3540,   # Philips Digital Mammography Sweden AB
    9062,   # PHILIPS ORAL HEALTHCARE, LLC
    11650,  # PHILIPS RESPIRONICS
    11713,  # Philips Healthcare Solutions
    3536,   # Philips India Limited
    11655,  # BIOTEL HEART / PHILIPS
    3533,   # Philips Electronics Nederland B.V.
    3521,   # PHILIPS FRANCE
]

IFU_ENGLISH_FACETS = [
    {"filterFacetCount": True, "injectionDepth": 1000, "numberOfValues": 60,
     "sortCriteria": "automatic", "resultsMustMatch": "atLeastOneValue", "type": "specific",
     "currentValues": [{"value": "English (US)", "state": "selected"}, {"value": "English", "state": "selected"}],
     "freezeCurrentValues": True, "isFieldExpanded": False, "preventAutoSelect": True,
     "field": "ps_language", "facetId": "ps_language", "tabs": {}, "activeTab": ""},
    {"filterFacetCount": True, "injectionDepth": 1000, "numberOfValues": 60,
     "sortCriteria": "automatic", "resultsMustMatch": "atLeastOneValue", "type": "specific",
     "currentValues": [{"value": "Instruction for Use", "state": "selected"}],
     "freezeCurrentValues": True, "isFieldExpanded": False, "preventAutoSelect": True,
     "field": "ps_contenttype", "facetId": "ps_contenttype", "tabs": {}, "activeTab": ""},
]

# Words too generic to count as a distinguishing family match on their
# own -- same role as Grason-Stadler's GENERIC_TOKENS. Includes Philips'
# own broad product-category names ("transducer", "workspace"), not just
# boilerplate English -- confirmed live: "Transducer" alone as a family
# word matched a generic disinfectant/cleaning-supplies document via
# plain substring ("...Ultrasound Systems and Transducers" contains
# "transducer"), nothing to do with any specific transducer model.
PHILIPS_GENERIC_TOKENS = {
    "philips", "system", "systems", "ultrasound", "diagnostic", "instructions",
    "instruction", "use", "for", "with", "the", "and", "guide", "manual",
    "transducer", "transducers", "cable", "accessory", "accessories",
}

# Philips' own ps_contenttype facet values, mapped onto this project's
# existing taxonomy -- same "map where it's unambiguous, fall through to
# classify_document for the rest" pattern as baxter.py's BAXTER_DOC_TYPE_MAP.
PHILIPS_DOC_TYPE_MAP = {
    "Instruction for Use": "IFU",
    "Product user manuals (IFU)": "IFU",
    "Technical Description": "Specification Sheet",
    "Technical Reference Guide": "Specification Sheet",
    "DICOM Conformance Statement": "Specification Sheet",
    "IHE Integration Statements": "Specification Sheet",
    "Declaration of Compatibility": "Compliance Certificate",
    "EU Declaration of conformity": "Compliance Certificate",
    "Addendum": "Specification Sheet",
}


def _family_word(model_name):
    """Extracts just the leading, non-generic brand/family word from a
    marketing model name, e.g. "Affiniti 50 Diagnostic Ultrasound
    System" -> "Affiniti". See module docstring point 1 for why
    searching the full model_name doesn't work."""
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", model_name or ""):
        if len(word) >= 4 and word.lower() not in PHILIPS_GENERIC_TOKENS:
            return word
    return None


def _candidate_terms(model_number, model_name):
    """Two terms, tried in order: the stripped family word from
    model_name (the term that actually finds real documents, per module
    docstring point 1), then the catalog's own model_number as-is (rarely
    returns anything, confirmed live, but on the rare occasion it does
    match something, that's a real identifier worth "high" confidence --
    see match_result)."""
    terms = []
    family = _family_word(model_name)
    if family:
        terms.append(family)
    if model_number and model_number.strip():
        terms.append(model_number.strip())
    return terms


def _tokenize(s):
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) >= 3}


def _search_term(session, term):
    """One request per term, sorted by relevancy (not recency --
    confirmed live that sorting a broad query by date can push the
    actually-relevant family documents out of the results entirely; see
    module docstring point 1). No deeper pagination attempted: a properly
    stripped family-word query puts real matches at the very top,
    confirmed live, so NUMBER_OF_RESULTS=50 is ample headroom."""
    body = {
        "locale": "en-US", "debug": False, "tab": "default", "referrer": None,
        "timezone": "America/New_York",
        "fieldsToInclude": ["author", "language", "urihash", "objecttype", "collection", "source",
                              "permanentid", "ps_contenttype", "ps_language", "ps_pubdate", "filetype",
                              "size", "ps_productid", "ps_modality"],
        "q": term, "enableQuerySyntax": False, "searchHub": "HSDocumentation",
        "sortCriteria": "relevancy",
        "analytics": {"clientId": "massrx-catalog-pipeline", "clientTimestamp": None,
                       "documentReferrer": None, "documentLocation": None,
                       "originContext": "Search", "actionCause": "searchboxSubmit", "capture": True,
                       "source": ["@coveo/headless@3.49.3"]},
        "facets": IFU_ENGLISH_FACETS, "facetOptions": {"freezeFacetOrder": True},
        "numberOfResults": NUMBER_OF_RESULTS,
    }
    try:
        resp = session.post(API_URL, headers=API_HEADERS, json=body, timeout=REQUEST_TIMEOUT)
        data = resp.json()
    except Exception:
        return
    for r in data.get("results", []):
        yield r


def _match_result(norm_term, r, term=None):
    """"high" confidence is reserved for a match on the catalog's own
    model_number (a real, specific identifier) -- see module docstring
    point 2 for why a family-word match, however it's found (substring
    or token-overlap), can never be more than "medium": the family word
    alone can't prove which exact software version/device row is meant.
    `term` (raw, word-boundaries-intact) is needed for tokenizing --
    `norm_term` ("affiniti140") has no word boundaries left."""
    title = r.get("title") or ""
    term_is_identifier = bool(term) and any(ch.isdigit() for ch in term)

    if norm_term and norm_term in normalize(title):
        if term_is_identifier:
            return "title", title  # high (default) -- matched on a real catalog identifier
        return "title", title, "medium"  # matched only on the bare family word

    if term_is_identifier:
        return None  # a bare identifier string isn't meaningful to token-match

    term_tokens = _tokenize(term) - PHILIPS_GENERIC_TOKENS
    if not term_tokens:
        return None
    title_tokens = _tokenize(title) - PHILIPS_GENERIC_TOKENS
    shared = {t for t in (term_tokens & title_tokens) if len(t) >= 4}
    if shared:
        return "family_token", sorted(shared)[0], "medium"
    return None


def _doc_id(r):
    return r.get("raw", {}).get("permanentid") or r.get("uniqueId")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw", {})
    return {
        "uri": r.get("uri"),
        "ps_contenttype": raw.get("ps_contenttype"),
        "ps_pubdate": raw.get("ps_pubdate"),
        "ps_productid": raw.get("ps_productid"),
        "filetype": raw.get("filetype"),
    }


def _build_source_url(m):
    return m["uri"]


def _download(m, session):
    """download_pdf's magic-byte check naturally rejects Philips' .zip
    IFU packages (confirmed live some IFUs are shipped as .zip, not
    .pdf) -- out of scope here, same as every other non-PDF asset type
    in this project; they just count as download_failed rather than
    crashing anything."""
    return download_pdf(m["uri"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    mapped = PHILIPS_DOC_TYPE_MAP.get(m.get("ps_contenttype"))
    if mapped:
        return mapped
    result = classify_document(url=m["uri"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="philips",
    oem_ids=PHILIPS_OEM_IDS,
    out_path=OUT_PATH,
    candidate_terms=_candidate_terms,
    search_term=_search_term,
    match_result=_match_result,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=2,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="philips_coveo_verified_search",
    default_s3_prefix=S3_PREFIX,
)
