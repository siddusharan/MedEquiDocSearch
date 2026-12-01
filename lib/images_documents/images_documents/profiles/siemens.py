"""
Siemens Healthineers doclib OemApiProfile. Migrated from
scripts/siemens_verify_matches.py + scripts/download_scan_upload_siemens.py,
with two deliberate, called-out changes (not silent parity drift):

1. `out_path` moves from an ephemeral job-tmp path to a committed
   repo-root file (`siemens_confirmed_matches.json`), matching Baxter's
   already-committed convention -- the original path
   (~/.claude/jobs/55171092/tmp/...) was specific to one past session and
   was never meant to be permanent.
2. `download` now does the same magic-byte `%PDF-` check Baxter's profile
   already does (via the shared oem_api_pipeline.download_pdf helper),
   upgrading from a Content-Type-header-only check -- a real parity gap
   between the two original scripts (Baxter's own docstring already
   called this check "required in general").

Design notes (superseded an earlier single-term/title-only/first-match-
only version that missed a lot of real matches):
  - tries BOTH model_number and model_name as search terms
  - matches against title, partNumber, productCodes, and keywords -- the
    doclib `search` param already full-text-indexes all of these
  - paginates (page=2..15) when a term's total result count is small/
    medium (<=150), to catch matches past the first 5-10 results; skips
    extra pages on generic/noisy terms with huge totals
  - collects multiple distinct document matches per device (not just the
    first hit)

MassRx's Siemens-affiliated "devices" are a mix of real capital equipment
AND reagents/consumables/QC materials/calibrators under the same OEM IDs.
Restricting search to DEVICE_MANUAL_TYPES (the device/software manual
taxonomy IDs) filters reagent noise out at the source -- confirmed live,
a reagent's product code returns 0 results under this filter, while a
real device's manual search is unaffected.
"""
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

API_URL = "https://doclib.siemens-healthineers.com/rest/v1/documents"
VIEW_URL = "https://doclib.siemens-healthineers.com/rest/v1/view"
OUT_PATH = confirmed_matches_path("siemens")
ROWS_PER_PAGE = 10           # API returns 10 regardless of `rows` value
MAX_PAGES_IF_TIGHT = 15      # only paginate when the term isn't generic/noisy
TIGHT_TOTAL_THRESHOLD = 150  # total <= this -> safe to paginate fully

# Empirically chosen device/software manual category IDs -- confirmed
# live to exclude reagent/lot-QC noise (see module docstring).
DEVICE_MANUAL_TYPES = "114,272,351,273"

# Confirmed live via catalog.oem_details -- the Siemens Healthineers
# corporate family's OEM IDs (previously inline in siemens_verify_matches.py's
# own SQL WHERE clause; extracted here as an explicit named list to match
# Baxter's profile shape).
SIEMENS_OEM_IDS = [
    6984, 8326, 2779, 2778, 6983, 2831, 2832, 2777, 8327, 11694,
    # 7504 added 2026-09-22: "Corindus, Inc." -- Siemens Healthineers
    # acquired Corindus Vascular Robotics in 2019; catalog.device_details
    # confirms real Corindus product-line devices ("CorPath GRX Drive
    # Gear", "CorPath GRX Control Console", ...), not a coincidental name
    # match. Flagged by oem_tier_scout.py against siemens-healthineers.com
    # as "Coveo" (a homepage-only marketing-search widget, not the real
    # `doclib` API this profile actually uses) -- same site, real
    # subsidiary, so the existing doclib mechanism applies unchanged.
    7504,
]


def _search_term(session, term):
    """Yields result dicts across pages, capped per
    TIGHT_TOTAL_THRESHOLD/MAX_PAGES_IF_TIGHT."""
    try:
        resp = session.get(API_URL, params={"search": term, "rows": ROWS_PER_PAGE,
                                              "document-types": DEVICE_MANUAL_TYPES}, timeout=15)
        data = resp.json()
    except Exception:
        return
    results = data.get("data", [])
    for r in results:
        yield r

    total = int(data.get("meta", {}).get("total", 0) or 0)
    if total <= TIGHT_TOTAL_THRESHOLD:
        pages_needed = min(MAX_PAGES_IF_TIGHT, -(-total // ROWS_PER_PAGE))  # ceil div
        for page in range(2, pages_needed + 1):
            try:
                resp = session.get(API_URL, params={"search": term, "rows": ROWS_PER_PAGE,
                                                      "page": page,
                                                      "document-types": DEVICE_MANUAL_TYPES}, timeout=15)
                data = resp.json()
            except Exception:
                continue
            for r in data.get("data", []):
                yield r


def _match_result(norm_term, r, term=None):
    """Returns (match_field, matched_value) if r matches norm_term, else
    None. `accessible` gate first -- an inaccessible doc isn't a usable
    match regardless of text overlap."""
    attrs = r.get("attributes", {})
    if not attrs.get("accessible"):
        return None

    part_number = normalize(attrs.get("partNumber"))
    if part_number and (norm_term == part_number or norm_term in part_number):
        return "partNumber", attrs.get("partNumber")

    for code in (attrs.get("productCodes") or []):
        if norm_term == normalize(code):
            return "productCode", code

    title = attrs.get("title", "")
    if norm_term in normalize(title):
        return "title", title

    for kw in (attrs.get("keywords") or []):
        if norm_term == normalize(kw):
            return "keyword", kw

    return None


def _doc_id(r):
    return r.get("id")


def _doc_title(r):
    return r.get("attributes", {}).get("title")


def _extra_fields(r):
    attrs = r.get("attributes", {})
    return {"product_codes": attrs.get("productCodes"), "type_id": attrs.get("documentType")}


def _build_source_url(m):
    return f"{VIEW_URL}?document-id={m['document_id']}"


def _download(m, session):
    """Same magic-byte %PDF- check Baxter's profile uses (deliberate
    upgrade from the original Content-Type-header-only check -- see
    module docstring)."""
    return download_pdf(_build_source_url(m), session=session, timeout=30)


def _classify(m):
    result = classify_document(url=m.get("title"), title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="siemens",
    oem_ids=SIEMENS_OEM_IDS,
    out_path=OUT_PATH,
    search_term=_search_term,
    match_result=_match_result,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=200,
    max_matches_per_device=10,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="siemens_doclib_verified_search",
    default_s3_prefix="siemens-healthineers",
)
