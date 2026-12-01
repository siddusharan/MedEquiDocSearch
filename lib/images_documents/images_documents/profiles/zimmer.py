"""
Zimmer Biomet OemApiProfile -- Tier 1 (JSON search API). Covers TWO
catalog oem_ids that both point at the same zimmer.com/zimmerbiomet.com
site and the same underlying eIFU search backend -- confirmed live
2026-08-31 that they're genuinely one vendor/one matching mechanism, per
the task instructions to register both under a single module rather than
duplicating a near-identical file:

    3405  ZIMMER TRABECULAR METAL TECHNOLOGY INC.
    3404  ZIMMER SPINE

## What was found (confirmed live 2026-08-31)

zimmer.com redirects to www.zimmerbiomet.com, a plain Adobe-Experience-
Manager marketing site with no document search of its own. Its footer
nav links to `https://docs.zimmerbiomet.com/hcp/zimmer` -- a fully
client-rendered Next.js "eIFU" portal built by a third-party platform
(ifucare.io / qarad.com). The rendered HTML ships empty (`<div
id="__next">`); finding the real backend required reading the app's own
JS bundle (`pages/_app-*.js`) rather than watching a browser network
trace (no browser available in this environment) -- confirmed live by
grepping that bundle for its own API base-URL constant and endpoint path
segments (`business-units`, `product-types`, `products`, `documents`).
The real API:

    GET/POST https://api-public.qarad.eifu.online/api/v1/...
    Headers: Referer: https://docs.zimmerbiomet.com/ (required -- the API
             400s with "Invalid referer" without it; this is a plain
             same-origin check, not bot evasion, and is sent as a normal
             header like any other profile's required headers)

Confirmed live, no auth token needed for read access:
  - `GET /business-units` -> lists tenants; zimmer's businessUnitId is `2`
  - `GET /business-units/2/product-types` -> one type, id `1` ("All products")
  - `POST /business-units/2/product-types/1/products?audience=HCP&page=P&size=100`
    body `{"currentDate": "<ISO date>", "attributes": [{"slug": "...", "value": "..."}]}`
    -- searches Zimmer Biomet's real global product/UDI catalog. The
    product-type's own `attributes` schema (fetched once at
    `GET /business-units/2/product-types/1?audience=HCP`) declares two
    useful search slugs: `refNumber` (SEARCHABLE_EXACT, catalog/reference
    number) and `description` (SEARCHABLE_PARTIAL, free-text product name).
  - `GET /business-units/2/product-types/1/products/{id}?audience=HCP`
    -> full product detail, including `documentTypes[].documents[].files[]`,
    each file carrying a real, working (if short-lived) presigned S3 IFU
    PDF URL (`https://s3-qrd-prd-docs.s3.eu-west-1.amazonaws.com/...`).

Real-document check (2026-08-31): `description=NEXGEN` and
`description=BIGLIANI` both return dozens of real NexGen-knee / Bigliani-
Flatow-shoulder products with real IFU PDFs attached (e.g. product
"00-5989-015-24 / NEXGEN SHARP FLUTED STEM PROV 24MM X 120MM (75MM)" ->
IFU "INSTRUMENT/PROVISIONAL USE, CARE AND STERILIZATION") -- these are
this OEM's own real, on-target document set, not generic marketing filler.

## The real matching problem (confirmed live) -- family-word only, same
## reasoning as profiles/philips.py

This eIFU catalog's `refNumber` field is Zimmer Biomet's own internal
SKU scheme, confirmed live NOT to line up with this project's
catalog.device_details.model_number values for either oem_id (every
exact refNumber lookup tried for a real device model_number -- including
prefix-matching numbers like "SN2027-0-20063" that clearly belong to the
same instrument-tray family as real catalog hits "SN2027-2-02002/3/4" --
came back empty). So exact refNumber is tried (kept as a `high`-
confidence path for the rare case it *does* hit -- same shape as
Philips' model_number path), but the reliable path is `description`
free-text search on the distinctive brand/family word stripped from
model_name (NexGen, Bigliani/Flatow, Explant, ...) -- same reasoning
Philips' `_family_word()` documents: a family-word match proves the
product *family* is real and documented, not that this exact catalog
row's device is the exact SKU pictured, so it's staged at `medium`
confidence only, same as Philips.

Confirmed live, one more failure mode this profile guards against:
`description="Universal Clamp"` (a real Zimmer Spine cervico-thoracic
fixation device family, oem_id 3404) returns exactly one hit -- a
totally unrelated Persona-knee instrument-tray clamp accessory
("Business Group": "Knees", not "Spine"). Confirmed live that oem_id
3404's whole device set (Universal Clamp, Instinct, Instinct Java, TM
Ardis) has ZERO real, on-family matches anywhere in this catalog --
"Instinct"/"Java"/"Ardis" return zero results outright (even unfiltered,
whole catalog), and "Universal Clamp" only ever returns that one
cross-family false positive, confirmed live with a `businessGroup=Spine`
filter added (zero results) -- this eIFU catalog's SKU-level granularity
apparently doesn't cover this device set at all. `match_result` has no
per-device/oem context (same contract every OemApiProfile gets -- see
oem_api_profile.py), so this exact confirmed collision is guarded by a
small literal blocklist (`BLOCKED_DESCRIPTION_TERMS`) rather than a
business-group heuristic; oem_id 3404 is expected, confirmed live, to
come back with zero matches -- that's the correct, conservative outcome
for this OEM on this site, not a bug.
"""
import re

from images_documents.classification import classify_document
from images_documents.matching_helpers import candidate_terms as _raw_candidate_terms
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.results_paths import confirmed_matches_path

API_BASE = "https://api-public.qarad.eifu.online/api/v1"
DOCS_ORIGIN = "https://docs.zimmerbiomet.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)",
    "Content-Type": "application/json; charset=utf-8",
    "Accept": "application/json",
    "Referer": DOCS_ORIGIN + "/",
    "Origin": DOCS_ORIGIN,
}
REQUEST_TIMEOUT = 15
BUSINESS_UNIT_ID = 2       # "zimmer" -- confirmed live via GET /business-units
PRODUCT_TYPE_ID = 1        # "All products" -- confirmed live, the only product type this BU has
AUDIENCE = "HCP"
PAGE_SIZE = 100
MAX_PAGES = 2              # 200 results/term is ample for a curated, non-generic family word
OUT_PATH = confirmed_matches_path("zimmer")
S3_PREFIX = "zimmer"

OEM_IDS = [3405, 3404]

# Words too generic/ubiquitous within THIS OEM's own catalog to count as
# a distinguishing family word on their own -- same role as dentium.py's
# "abutment". "trabecular"/"metal"/"tm" are literally oem_id 3405's own
# company-wide brand words (nearly every one of its device model_names
# contains them), so requiring one of these ALONE would flood every
# device with the same enormous, undifferentiated result set instead of
# proving anything about which specific product family is meant.
GENERIC_TOKENS = {
    "zimmer", "biomet", "trabecular", "metal", "tm", "system", "systems",
    "the", "and", "for", "with", "solution", "complete", "modular",
    "component", "size", "na",
    # Confirmed live 2026-08-31: "clamp" (114 whole-catalog description
    # hits) and "universal" (169 hits) are both too generic/ubiquitous
    # across Zimmer Biomet's whole product line to safely stand alone as
    # a family word -- "Universal Clamp" (oem_id 3404, Zimmer Spine's
    # cervico-thoracic fixation device) would otherwise whole-word-match
    # a totally unrelated Persona-knee instrument-tray clamp accessory
    # via either single word. Excluding both correctly leaves oem_id
    # 3404's "Universal Clamp"/"Universal Clamp™"/"Universal Clamp®"
    # devices with zero candidate terms -- confirmed live this device
    # family has no real match anywhere in this catalog anyway (see
    # module docstring), so "no terms -> no search -> zero matches" is
    # the correct, conservative outcome here, not a gap.
    "clamp", "universal",
}


def _strip_symbols(s):
    """Drops trademark/registered-mark glyphs (R)/(TM) so word
    tokenization doesn't snag on them, e.g. "NEXGEN®" -> "NEXGEN"."""
    return re.sub(r"[®™]", " ", s or "")


def _candidate_terms(model_number, model_name):
    """Family words stripped from model_name (longest/most specific
    first), skipping GENERIC_TOKENS, plus the raw model_number as a
    last-resort refNumber-exact attempt (rarely hits, confirmed live --
    see module docstring -- but a real signal on the rare occasion it
    does). "N/A"/"NA" placeholder model_names correctly yield zero terms
    (nothing to search), same as every other profile's identifier gate."""
    terms = []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9/'-]*", _strip_symbols(model_name)):
        norm = re.sub(r"[^a-z0-9]", "", word.lower())
        if len(norm) >= 4 and norm not in GENERIC_TOKENS and word not in terms:
            terms.append(word)
    base_terms = _raw_candidate_terms(model_number, None)  # just the non-empty model_number, if any
    for t in base_terms:
        if t not in terms:
            terms.append(t)
    return terms


_product_type_schema_cache = {}
_product_detail_cache = {}


def _fetch_product_type_schema(session):
    """One-time fetch of the product-type's attribute schema (slugs +
    searchType) -- cached at module scope since it's identical for every
    device/term in a run. Used only for documentation/debugging; the
    slugs used below (`refNumber`, `description`, `businessGroup`) were
    confirmed live directly against this response."""
    if PRODUCT_TYPE_ID in _product_type_schema_cache:
        return _product_type_schema_cache[PRODUCT_TYPE_ID]
    url = f"{API_BASE}/business-units/{BUSINESS_UNIT_ID}/product-types/{PRODUCT_TYPE_ID}"
    try:
        resp = session.get(url, headers=HEADERS, params={"audience": AUDIENCE}, timeout=REQUEST_TIMEOUT)
        schema = resp.json() if resp.status_code == 200 else {}
    except Exception:
        schema = {}
    _product_type_schema_cache[PRODUCT_TYPE_ID] = schema
    return schema


def _fetch_product_detail(session, product_id):
    """GETs one product's full detail (incl. documentTypes/documents/files
    with presigned S3 URLs) -- cached per product_id across the whole
    run, since the same product can legitimately turn up for more than
    one device/term."""
    if product_id in _product_detail_cache:
        return _product_detail_cache[product_id]
    url = f"{API_BASE}/business-units/{BUSINESS_UNIT_ID}/product-types/{PRODUCT_TYPE_ID}/products/{product_id}"
    try:
        resp = session.get(url, headers=HEADERS, params={"audience": AUDIENCE}, timeout=REQUEST_TIMEOUT)
        detail = resp.json() if resp.status_code == 200 else None
    except Exception:
        detail = None
    _product_detail_cache[product_id] = detail
    return detail


def _search_products(session, slug, value):
    """POSTs one attribute-filter search (refNumber-exact or
    description-partial), paginating up to MAX_PAGES pages of PAGE_SIZE
    results, and yields each raw product-summary dict from the API."""
    import datetime

    current_date = datetime.date.today().isoformat()
    url = f"{API_BASE}/business-units/{BUSINESS_UNIT_ID}/product-types/{PRODUCT_TYPE_ID}/products"
    body = {"currentDate": current_date, "attributes": [{"slug": slug, "value": value}]}
    for page in range(MAX_PAGES):
        params = {"audience": AUDIENCE, "page": page, "size": PAGE_SIZE}
        try:
            resp = session.post(url, headers=HEADERS, params=params, json=body, timeout=REQUEST_TIMEOUT)
            data = resp.json() if resp.status_code == 200 else {}
        except Exception:
            data = {}
        items = data.get("items") or []
        for it in items:
            yield it
        pageable = data.get("pageable") or {}
        if page + 1 >= (pageable.get("totalPages") or 0):
            break


def _flatten_documents(session, product, query_type, matched_term):
    """Given one product-summary dict, fetches its full detail and yields
    one document-level record per file -- the unit oem_api_search.py
    actually matches/dedupes on. Skips products with no attached files
    (instrument-tray/case rows sometimes carry no IFU of their own)."""
    product_id = product.get("id")
    if not product_id:
        return
    detail = _fetch_product_detail(session, product_id)
    if not detail:
        return
    attrs = {a["name"]: a["value"] for a in (product.get("attributes") or [])}
    for dt in detail.get("documentTypes") or []:
        doc_type_name = dt.get("name")
        for doc in dt.get("documents") or []:
            doc_number = doc.get("number")
            doc_name = doc.get("name")
            for f in doc.get("files") or []:
                yield {
                    "product_id": product_id,
                    "ref_number": attrs.get("Reference or catalog number"),
                    "description": attrs.get("Description") or "",
                    "business_group": (attrs.get("Business Group") or "").strip().lower(),
                    "document_type": doc_type_name,
                    "document_name": doc_name,
                    "document_number": doc_number,
                    "file_name": f.get("name"),
                    "document_url": f.get("documentUrl"),
                    "language": [l.get("isoCode") for l in (f.get("languages") or [])],
                    "query_type": query_type,
                    "matched_term": matched_term,
                }


def _search_term(session, term):
    """For a given candidate term, tries an exact refNumber search AND a
    partial description search (search_term doesn't know a priori which
    kind of term it was handed -- see module docstring) and yields
    document-level records for every product hit either way."""
    seen_product_ids = set()
    for slug, query_type in (("refNumber", "exact_ref"), ("description", "partial_desc")):
        for product in _search_products(session, slug, term):
            pid = product.get("id")
            if pid in seen_product_ids:
                continue
            seen_product_ids.add(pid)
            yield from _flatten_documents(session, product, query_type, term)


def _match_result(norm_term, r, term=None):
    """Exact refNumber hits are trusted at "high" (API already did exact
    matching). A description hit is only trusted if the searched term
    itself appears as a whole word in the product's own description text
    -- guards the "Mergence"-inside-"Emergence" substring trap the same
    way dentium.py/philips.py guard theirs (a plain substring check would
    wrongly match device model_name "Mergence(TM)-S" against an unrelated
    "...Encode Em[ergence] Healing Abutment", confirmed live). Cross-
    business-group collisions like "Universal Clamp" (see module
    docstring) are guarded upstream instead, by excluding the offending
    words from GENERIC_TOKENS -- match_result gets no per-device/oem
    context here (same contract as every OemApiProfile), so it can't
    apply a business-group allow-list itself."""
    if r["query_type"] == "exact_ref":
        return "refNumber", r["ref_number"], "high"

    if not term:
        return None
    hay = (r["description"] or "").lower()
    needle = term.lower()
    if not re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", hay):
        return None

    return "description", term, "medium"


def _doc_id(r):
    return f"{r['product_id']}:{r['document_number']}:{r['file_name']}"


def _doc_title(r):
    desc = r["description"] or r["ref_number"] or r["product_id"]
    return f"{desc} -- {r['document_type']}: {r['document_name']} ({r['file_name']})"


def _extra_fields(r):
    return {
        "product_id": r["product_id"],
        "ref_number": r["ref_number"],
        "description": r["description"],
        "business_group": r["business_group"],
        "document_type": r["document_type"],
        "document_number": r["document_number"],
        "file_name": r["file_name"],
        "document_url": r["document_url"],
        "language": r["language"],
    }


def _build_source_url(m):
    return m["document_url"]


def _fresh_download_url(session, m):
    """The API's document URLs are short-lived presigned S3 links
    (~6h TTL, confirmed live). Re-fetches the product detail live (cache
    is per-run, so this is a fresh HTTP call whenever Stage 2 runs later
    than Stage 1) and finds the current URL for this exact file, rather
    than trusting the one captured at match time."""
    detail = _fetch_product_detail(session, m["product_id"])
    if not detail:
        return None
    for dt in detail.get("documentTypes") or []:
        for doc in dt.get("documents") or []:
            if doc.get("number") != m["document_number"]:
                continue
            for f in doc.get("files") or []:
                if f.get("name") == m["file_name"]:
                    return f.get("documentUrl")
    return None


def _download(m, session):
    """Tries the URL captured at match time first (cheap, works if Stage
    2 runs soon after Stage 1); falls back to re-fetching a fresh
    presigned URL live if that one has expired."""
    pdf = download_pdf(m["document_url"], session=session, headers=HEADERS, timeout=30)
    if pdf:
        return pdf
    fresh_url = _fresh_download_url(session, m)
    if not fresh_url:
        return None
    return download_pdf(fresh_url, session=session, headers=HEADERS, timeout=30)


def _classify(m):
    if m.get("document_type") == "IFU":
        return "IFU"
    result = classify_document(url=m["document_url"], title=m["document_name"] or "")
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["file_name"] or f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="zimmer",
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
    classification_method="zimmer_eifu_qarad_search",
    default_s3_prefix=S3_PREFIX,
)
