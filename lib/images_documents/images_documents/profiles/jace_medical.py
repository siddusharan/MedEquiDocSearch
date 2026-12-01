"""
Jace Medical, LLC (oem_id 5752) OemApiProfile -- Tier 1 (JSON search
API). The scout's evidence_url (jacemed.com/support) turned out to be
irrelevant -- discovered live 2026-08-31 that jacemed.com now 302s
straight to www.zimmerbiomet.com: Jace Medical (maker of the SternaLock
sternal-closure hardware line seen throughout this OEM's catalog rows --
Sternalock EZ, SternaLock 360, Manubrium/Bridge/Double-V plates, locking
screws, plate benders/cutters) was acquired by Zimmer Biomet and folded
into its "CMF & Thoracic" business group.

Zimmer Biomet's own document search backend is the same third-party eIFU
platform (ifucare.io / qarad.com) already reverse-engineered for
profiles/zimmer.py (oem_ids 3405/3404) -- see that module's docstring for
how the API base URL and endpoint path segments were found by reading
the portal's JS bundle. This module is a separate profile rather than a
third oem_id folded into zimmer.py because the real matching strategy
here is meaningfully different (see below): Jace's catalog model_numbers
turn out to line up almost exactly with Zimmer's own `refNumber` field
(confirmed live, unlike either of zimmer.py's two oem_ids, where exact
refNumber essentially never hits), and a `businessGroup` filter
("CMF & Thoracic") is available and needed here to keep the generic
hardware-component words this OEM's catalog is full of (Screw, Plate,
Wire, Cutter, Bender, ...) from colliding with Zimmer Biomet's enormous
knee/hip/spine/trauma catalog -- zimmer.py has no such filter in active
use (its own GENERIC_TOKENS blocklist approach is the right fix for
*its* two oem_ids, but would have to exclude nearly this whole OEM's
vocabulary to be safe, whereas the businessGroup filter solves it
directly and precisely instead).

## What was found (confirmed live 2026-08-31)

    GET/POST https://api-public.qarad.eifu.online/api/v1/...
    Headers: Referer: https://docs.zimmerbiomet.com/ (required -- a plain
             same-origin check the API 400s without, not bot evasion)

  - `business-units` id `2` is "zimmer" (same tenant as zimmer.py).
  - `GET /business-units/2/product-types/1?audience=HCP` declares a
    `businessGroup` attribute (slug `businessGroup`, SEARCHABLE_DROPDOWN)
    with an explicit value "CMF & Thoracic" -- Jace/SternaLock's own
    business group, confirmed live on real product hits below.
  - `POST /business-units/2/product-types/1/products?audience=HCP&page=P&size=N`
    body `{"currentDate": ..., "attributes": [...]}` -- searching
    `refNumber` exact on this OEM's own model_number is confirmed live to
    hit directly and correctly for the large majority of devices tried,
    e.g. model_number "100.035.16" -> exactly one product, description
    "LOCKING SCREW 16MM GOLD", whose detail carries a real attached IFU
    ("SternaLock EZ Sternal Closure System", file
    01-50-1755_sternalock_ez_sternal_closure_system.pdf) -- and
    model_number "115.203.04" -> "BRIDGE BOX PLATE 4 HOLE BLUE", matching
    this OEM's own catalog row "Bridge Box Plate, 4 Holes" exactly. This
    is a real, verified-live identifier match, not a coincidence: Jace's
    published catalog numbers and Zimmer's post-acquisition internal
    refNumber field are, confirmed live, the same numbering scheme.
  - For the model_numbers that don't hit refNumber-exact, a
    `description` partial-text search on a family word from model_name,
    combined with `businessGroup=CMF & Thoracic`, is confirmed live to
    stay precise even for very generic single words this OEM's catalog
    is full of -- e.g. description="Plate Cutter" with the businessGroup
    filter returns exactly one hit ("Instr Plate Cutter"), not a flood of
    unrelated knee/hip instrument-tray plate/cutter accessories from the
    rest of Zimmer Biomet's catalog.

## Matching strategy / confidence

1. **refNumber exact on model_number** -- tried first. High confidence:
   this eIFU catalog does its own exact matching on this field, and (per
   above) it's confirmed to be the *same* identifier scheme as this
   OEM's own catalog numbers, not just a family/version-level match --
   same "high" reasoning as baxter.py's model_number path, stronger than
   zimmer.py's own refNumber path (which only rarely hits at all for its
   two oem_ids).
2. **description + businessGroup="CMF & Thoracic"** -- fallback for
   devices whose model_number doesn't hit refNumber-exact. A family word
   is stripped from model_name (skipping GENERIC_TOKENS, this OEM's own
   ubiquitous hardware-component vocabulary -- Screw/Plate/Wire/Holes/
   Cutter/Bender/etc. alone would otherwise prove nothing) and searched
   with the businessGroup filter always applied. Confidence "medium" --
   the businessGroup filter buys real precision, but this still isn't an
   exact-identifier match the way refNumber is.
"""
import re
import datetime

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
BUSINESS_UNIT_ID = 2       # "zimmer" -- confirmed live via GET /business-units (see zimmer.py)
PRODUCT_TYPE_ID = 1        # "All products" -- the only product type this BU has
AUDIENCE = "HCP"
PAGE_SIZE = 50
MAX_PAGES = 2
OUT_PATH = confirmed_matches_path("jace_medical")
S3_PREFIX = "jace_medical"

OEM_ID = 5752  # JACE MEDICAL, LLC

BUSINESS_GROUP = "CMF & Thoracic"  # confirmed live -- Jace/SternaLock's own group in this catalog

# This OEM's catalog is almost entirely generic orthopedic hardware
# component vocabulary (screws, plates, wires, benders, cutters, holes,
# ...) shared with the rest of Zimmer Biomet's whole product line -- see
# module docstring for why BUSINESS_GROUP is what actually keeps these
# precise, but these are still excluded from standing alone as the only
# search term (an empty/near-empty description query would otherwise
# just return the businessGroup's whole catalog, unfiltered).
GENERIC_TOKENS = {
    "the", "and", "for", "with", "system", "systems", "implant", "positioner",
    "screw", "plate", "wire", "holes", "hole", "cutter", "bender", "caddy",
    "case", "lid", "base", "kit", "pack", "pk", "reentry", "entry", "straight",
    "double", "single", "large", "small", "point", "size", "instr", "instrument",
}


def _strip_symbols(s):
    return re.sub(r"[®™,]", " ", s or "")


def _candidate_terms(model_number, model_name):
    """Raw model_number first (the refNumber-exact path -- confirmed
    live to be this profile's strongest signal, see module docstring),
    then a family word stripped from model_name for the description
    fallback path. "N/A"/"NA" placeholder model_names still yield the
    model_number term if it's a real value."""
    terms = []
    base_terms = _raw_candidate_terms(model_number, None)
    for t in base_terms:
        if t not in terms:
            terms.append(t)
    for word in re.findall(r"[A-Za-z][A-Za-z0-9/'-]*", _strip_symbols(model_name)):
        norm = re.sub(r"[^a-z0-9]", "", word.lower())
        if len(norm) >= 4 and norm not in GENERIC_TOKENS and word not in terms:
            terms.append(word)
    return terms


_product_detail_cache = {}


def _fetch_product_detail(session, product_id):
    """GETs one product's full detail (incl. documentTypes/documents/files
    with presigned S3 URLs) -- cached per product_id across the whole
    run, since the same product can legitimately turn up for more than
    one device/term (same caching shape as zimmer.py)."""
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


def _search_products(session, attributes):
    """POSTs one attribute-filter search, paginating up to MAX_PAGES
    pages of PAGE_SIZE results, and yields each raw product-summary dict
    from the API."""
    current_date = datetime.date.today().isoformat()
    url = f"{API_BASE}/business-units/{BUSINESS_UNIT_ID}/product-types/{PRODUCT_TYPE_ID}/products"
    body = {"currentDate": current_date, "attributes": attributes}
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
    one document-level record per file (same shape as zimmer.py)."""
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
                    "business_group": (attrs.get("Business Group") or "").strip(),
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
    """Tries refNumber-exact first (this profile's strong signal -- see
    module docstring); if that yields nothing, falls back to a
    description-partial search scoped with the businessGroup filter."""
    seen_product_ids = set()

    for product in _search_products(session, [{"slug": "refNumber", "value": term}]):
        pid = product.get("id")
        if pid in seen_product_ids:
            continue
        seen_product_ids.add(pid)
        yield from _flatten_documents(session, product, "exact_ref", term)

    if seen_product_ids:
        return  # refNumber already found this term's product(s); no need for the noisier fallback

    attributes = [
        {"slug": "description", "value": term},
        {"slug": "businessGroup", "value": BUSINESS_GROUP},
    ]
    for product in _search_products(session, attributes):
        pid = product.get("id")
        if pid in seen_product_ids:
            continue
        seen_product_ids.add(pid)
        yield from _flatten_documents(session, product, "partial_desc", term)


def _match_result(norm_term, r, term=None):
    """Exact refNumber hits are "high" -- confirmed live this OEM's own
    catalog numbers and Zimmer's refNumber field are the same identifier
    scheme (see module docstring), stronger than a generic family-word
    match. A description hit requires the searched term to appear as a
    whole word in the product's own description (guards the same
    substring trap dentium.py/philips.py/zimmer.py all guard) and is
    always "medium" -- the businessGroup filter buys precision, not
    proof of the exact SKU."""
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
    """The API's document URLs are short-lived presigned S3 links (~6h
    TTL, confirmed live). Re-fetches the product detail live and finds
    the current URL for this exact file, rather than trusting the one
    captured at match time (same reasoning as zimmer.py)."""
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
    name="jace_medical",
    oem_ids=[OEM_ID],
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
    classification_method="jace_medical_zimmerbiomet_eifu_qarad_search",
    default_s3_prefix=S3_PREFIX,
)
