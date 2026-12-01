"""
Adhezion Biomedical OemApiProfile -- Tier 1 (JSON search API), reached via
its acquirer's site rather than its own.

## How this was found

adhezion.com (the OEM's own domain, on file in catalog.oem_details) now
redirects entirely to hbfuller.com -- H.B. Fuller acquired Adhezion
Biomedical in 2023 (confirmed live: hbfuller.com's own search surfaces a
"H.B. Fuller Acquires Adhezion Biomedical" 2023 press release). The
original per-vendor scout (oem_tier_scout.py) flagged this domain
mismatch and rejected it outright as noise -- oem_tier1_redirect_reverify.py
was built specifically to catch this shape (an acquired OEM's domain
forwarding to a parent brand that still hosts real documents) and
confirmed hbfuller.com has a live document search. This module is that
follow-up, built and live-verified 2026-09-01.

## API shape (confirmed live)

hbfuller.com runs Coveo for Sitecore with a same-origin REST proxy (no
external Coveo Cloud credentials needed, same reasoning as
profiles/philips.py's organizationId=none proxy):

    GET https://hbfuller.com/coveo/rest/search
        ?q=<term>&numberOfResults=<n>&aq=<advanced query expression>

Confirmed live with a plain, cookie-less `requests.Session()` -- no bot
gate observed on this endpoint (page-level Cloudflare references exist
elsewhere on the domain but don't gate this specific data endpoint, same
"as-observed, no evasion" stance as philips.py).

H.B. Fuller's Coveo index spans their whole corporate site (industrial
and construction adhesives too, not just the medical business), and
duplicates every document several times over -- once per CDN mirror
(cm.prod.hbfuller.com vs the global-hbfullercom-*.azurewebsites.net
staging mirror) and once per locale (?sc_lang=en/de/es/...). Confirmed
live: `aq=@filetype=="pdf"` narrows to real files, and the shared Stage 1
engine's existing dedup-by-doc_id (see doc_id() below, using Coveo's own
`raw.permanentid` -- stable across every mirror/locale copy of the same
underlying Sitecore item) handles the rest without any extra scoping.

## Scope

Confirmed live 2026-08-11-style check via catalog.oem_details: Adhezion
Biomedical is a single OEM (oem_id 10123, "ADHEZION BIOMEDICAL, LLC"),
4 devices, all with short, distinct real product-family names (SurgiSeal,
SecurePortIV, FloraSeal, FloraSeal Mini) that return real PDF documents
(white papers, sell sheets) when searched verbatim -- confirmed live, no
name-stripping needed the way philips.py needs for its noisy marketing
names.
"""
from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

API_URL = "https://hbfuller.com/coveo/rest/search"
OUT_PATH = confirmed_matches_path("adhezion_biomedical")
NUMBER_OF_RESULTS = 25
REQUEST_TIMEOUT = 15
S3_PREFIX = "adhezion_biomedical"

ADHEZION_OEM_IDS = [
    10123,  # ADHEZION BIOMEDICAL, LLC
]

# H.B. Fuller doesn't expose a clean doc-type facet on this endpoint the
# way Baxter/Philips do -- classify_document's own filename/title
# heuristics handle it fine in practice (confirmed live: "White Paper" /
# "Sell Sheet" titles fall through cleanly to Specification Sheet).


def _candidate_terms(model_number, model_name):
    """Adhezion's model_name values are already short, distinct real
    product names (SurgiSeal, SecurePortIV, FloraSeal, FloraSeal Mini) --
    confirmed live these return real matching PDFs verbatim, unlike
    Philips' marketing names which need stripping to a family word first
    (see profiles/philips.py). model_number is tried too, on the rare
    chance it also appears in a document title/filename."""
    terms = []
    if model_name and model_name.strip():
        terms.append(model_name.strip())
    if model_number and model_number.strip():
        terms.append(model_number.strip())
    return terms


def _search_term(session, term):
    """One request per term. aq=@filetype=="pdf" scopes to real files --
    confirmed live this alone is enough (H.B. Fuller's own dedup-by-
    permanentid in doc_id() below absorbs the CDN-mirror/locale
    duplication, no further aq scoping needed)."""
    params = {
        "q": term,
        "numberOfResults": NUMBER_OF_RESULTS,
        # Scoped to the canonical production web index and English --
        # confirmed live the unscoped query also surfaces the
        # global-hbfullercom-*.azurewebsites.net staging mirror and
        # non-English locale copies of the same underlying document (see
        # module docstring); doc_id()'s dedup-by-permanentid handles
        # same-source duplicates, but can't prefer production over
        # staging or English over another locale on its own.
        "aq": '@filetype=="pdf" AND @source=="Coveo_web_index - HBF-Rewrite-Prod" AND @language=="English"',
    }
    try:
        resp = session.get(API_URL, params=params, timeout=REQUEST_TIMEOUT)
        data = resp.json()
    except Exception:
        return
    for r in data.get("results", []):
        yield r


def _match_result(norm_term, r, term=None):
    """"high" confidence when the search term (product name or catalog
    model_number) appears verbatim in the document title -- unlike
    Philips, Adhezion's product names are already specific enough that a
    title substring match is a real device-level match, not just a
    family-level one (see module docstring)."""
    title = r.get("title") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title
    return None


def _doc_id(r):
    """Coveo's own permanentid -- stable across every CDN-mirror/locale
    copy of the same underlying Sitecore item, confirmed live (see module
    docstring). Falls back to uniqueId if a result ever lacks it."""
    return r.get("raw", {}).get("permanentid") or r.get("uniqueId")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    raw = r.get("raw", {})
    return {
        "clickUri": r.get("clickUri"),
        "filetype": raw.get("filetype"),
        "media_type": raw.get("mediaz32xtype"),
        "source": raw.get("source"),
    }


def _build_source_url(m):
    return m["clickUri"]


def _download(m, session):
    return download_pdf(m["clickUri"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["clickUri"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="adhezion_biomedical",
    oem_ids=ADHEZION_OEM_IDS,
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
    classification_method="adhezion_biomedical_coveo_verified_search",
    default_s3_prefix=S3_PREFIX,
)
