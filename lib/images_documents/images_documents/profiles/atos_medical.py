"""
Atos Medical AB (oem_id 2) OemApiProfile -- Tier 1 (JSON search API),
Algolia. Discovered live 2026-08-19: atosmedical.com is a headless React
site whose global bootstrap JSON exposes a public Algolia search key and
a per-site index name directly:

    "algoliaSettings":{"searchAppId":"S36ND6JMMI","searchApiClientKey":"09c58834710ffb8e03d5827584675414"}
    site config: {"siteId":"qv12zCoooq","target":"live", ...}  (domain www.atosmedical.com)

...combined client-side into one multi-type index name `${siteId}-${target}`
= "qv12zCoooq-live" (confirmed live by reading the site's own bundled JS,
`assets/index-*.js`, which builds this exact string and queries it with a
`type:` facet filter for its site-search dropdown's separate sections
-- "(type:page OR type:product)", "type:document", "type:video-item", ...).
The `type:document` facet is exactly this project's target: a dedicated
IFU/document sub-index within the site's single Algolia index, distinct
from its product/marketing pages.

    POST https://S36ND6JMMI-dsn.algolia.net/1/indexes/qv12zCoooq-live/query
    Headers: X-Algolia-API-Key, X-Algolia-Application-Id
    Body: {"query": "<term>", "hitsPerPage": N, "filters": "type:document"}

A public, stable, unauthenticated search-only key (no refresh logic
needed, same as profiles/coopersurgical.py's Algolia key -- unlike
Sterngold/Smith & Nephew/Dentsply's short-lived signed tokens).

## Document hits serve the PDF directly at their own `url`

Confirmed live 2026-08-19: a `type:document` hit's `url` (e.g.
`/downloads/449/o2-adaptor-ifu`) is itself the download endpoint --
`GET https://www.atosmedical.com<url>` returns `Content-Type:
application/pdf` directly, no product-page scrape step needed (unlike
Sterngold/CooperSurgical's two-step Algolia-then-scrape shape).

## The real matching problem (confirmed live 2026-08-19) -- query needs stripping+shortening

Algolia's default query matching is AND-across-terms: the catalog's full
model_name verbatim ("Provox Vega 20Fr 4mm", trademark glyphs included)
returns zero hits against this index almost every time, confirmed live.
Two fixes, in `_candidate_terms`:

1. Strip `®`/`™` (Atos's own titles carry them inconsistently, so a
   term with them present never matches a title without them, or
   vice versa).
2. Progressively shorten to the leading 2-3 real words -- confirmed live
   this alone took a 15-device real-sample hit rate on `type:document`
   hits from ~0/15 (full model_name) to 9/15 (leading words), the best
   hit rate of any profile built in this batch. `match_result` requires
   at least one shared, non-generic (>=4 char) token between the
   shortened query and the document's own title before counting it as a
   match -- "medium" confidence, since a 2-3-word family match (not a
   full-string identifier match) can't prove the exact catalog SKU.
"""
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [2]  # Atos Medical AB -- only oem_id in catalog.oem_details flagged by the scout
OUT_PATH = confirmed_matches_path("atos_medical")

APP_ID = "S36ND6JMMI"
API_KEY = "09c58834710ffb8e03d5827584675414"
INDEX = "qv12zCoooq-live"
SEARCH_URL = f"https://{APP_ID}-dsn.algolia.net/1/indexes/{INDEX}/query"
SEARCH_HEADERS = {"X-Algolia-API-Key": API_KEY, "X-Algolia-Application-Id": APP_ID,
                   "Content-Type": "application/json"}
HITS_PER_PAGE = 10
BASE_URL = "https://www.atosmedical.com"

ATOS_GENERIC_TOKENS = {
    "atos", "medical", "provox", "freevent", "protrach", "the", "and", "for", "with",
}


def _clean(s):
    return re.sub(r"[®™]", "", s or "")  # strip (R)/(TM) glyphs -- see module docstring


def _candidate_terms(model_number, model_name):
    """Leading 2-3 real words of model_name, trademark glyphs stripped
    (see module docstring point 2), tried longest-first; falls back to
    the raw model_number as a last resort (rarely hits, but cheap)."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9]*", _clean(model_name))
    terms = []
    if len(words) >= 3:
        terms.append(" ".join(words[:3]))
    if len(words) >= 2:
        terms.append(" ".join(words[:2]))
    if words and words[0] not in terms:
        terms.append(words[0])
    if model_number and model_number.strip() and model_number.strip() not in terms:
        terms.append(model_number.strip())
    return terms


def _search_term(session, term):
    try:
        resp = session.post(SEARCH_URL, headers=SEARCH_HEADERS,
                             json={"query": term, "hitsPerPage": HITS_PER_PAGE,
                                   "filters": "type:document"}, timeout=15)
    except requests.RequestException:
        return
    if resp.status_code != 200:
        return
    try:
        data = resp.json()
    except ValueError:
        return
    for hit in data.get("hits", []):
        yield hit


def _match_result(norm_term, r, term=None):
    """At least one shared, non-generic (>=4 char) token between the
    (already shortened, see _candidate_terms) query and the document's
    own title -- see module docstring for why this can only be "medium"."""
    title = r.get("postTitle") or ""
    term_tokens = {t for t in re.findall(r"[a-z0-9]+", (term or "").lower())
                   if len(t) >= 4 and t not in ATOS_GENERIC_TOKENS}
    if not term_tokens:
        return None
    title_tokens = {t for t in re.findall(r"[a-z0-9]+", title.lower()) if len(t) >= 4}
    shared = term_tokens & title_tokens
    if shared:
        return "title_token", sorted(shared)[0], "medium"
    return None


def _doc_id(r):
    return r.get("objectID") or r.get("url")


def _doc_title(r):
    return r.get("postTitle")


def _extra_fields(r):
    return {
        "url": r.get("url"),
        "tags": r.get("tags"),
    }


def _build_source_url(m):
    return BASE_URL + m["url"]


def _download(m, session):
    return download_pdf(_build_source_url(m), session=session,
                         headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    tags = m.get("tags") or []
    if isinstance(tags, list) and any("ifu" in str(t).lower() for t in tags):
        return "IFU"
    title_lower = (m.get("title") or "").lower()
    if "ifu" in title_lower:
        return "IFU"
    result = classify_document(url=_build_source_url(m), title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="atos_medical",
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
    classification_method="atos_medical_algolia_document_search",
    default_s3_prefix="atos_medical",
)
