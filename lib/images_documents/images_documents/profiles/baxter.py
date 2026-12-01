"""
Baxter/Hillrom/Welch Allyn document-library OemApiProfile. Migrated
verbatim from scripts/baxter_verify_matches.py +
scripts/baxter_download_scan_upload.py -- no behavior change.

Searches Baxter's public document library (support.baxter.com -- the
Baxter/Hillrom/Welch Allyn family's centralized documentation portal,
discovered live 2026-08-10) for every MassRx device belonging to that OEM
family with a real identifier, verifying matches against title+description
using both model_number and model_name as search terms, paginating on
tight result sets, collecting up to MAX_MATCHES_PER_DEVICE distinct
documents per device.

API shape (confirmed live): GET .../documentLibrary.main_document_library.json
?q=<term>&page=<n> -- each response returns up to 18 docs, but the `page`
parameter advances the result window by only 10 per increment (i.e. pages
overlap), so pagination dedupes by doc `id` within one term's walk rather
than assuming disjoint pages.

Scope: 15 Baxter/Hillrom/Welch Allyn family OEMs confirmed live in
catalog.oem_details (238 devices, query verified 2026-08-11) --
BAXTER_FAMILY_OEM_IDS below. Deliberately EXCLUDES oem_id 3437 ("Baxter
Medical Systems GmbH + Co. KG", the Trumpf Medical brand, acquired by
Baxter separately from Hillrom): live-tested 2026-08-11 with two real
Trumpf product identifiers ("TruSystem", and part number "1773204"), both
returned numFound=0. This document library does not cover that brand.
"""
from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

API_URL = "https://support.baxter.com/content/hillrom/_jcr_content/servlets/documentLibrary.main_document_library.json"
BASE_URL = "https://support.baxter.com"
OUT_PATH = confirmed_matches_path("baxter")
MAX_PAGES_IF_TIGHT = 5       # only paginate when the term's total isn't huge
TIGHT_TOTAL_THRESHOLD = 50   # total <= this -> safe to paginate fully
RESULTS_PER_PAGE_STEP = 10   # observed live: "page" advances the window by 10 per increment

# Confirmed live 2026-08-11 via catalog.oem_details -- every OEM whose name
# matches baxter/hillrom/hill-rom/welch allyn/voalte/baxa, EXCLUDING oem_id
# 3437 (Trumpf Medical brand, confirmed out of scope -- see module docstring).
BAXTER_FAMILY_OEM_IDS = [
    1742,   # BAXTER CORPORATION ENGLEWOOD
    1740,   # BAXTER HEALTHCARE CORPORATION
    1741,   # BAXTER INTERNATIONAL INC.
    11683,  # Baxter (Mortara)
    1744,   # Baxter Healthcare SA
    11707,  # Baxter International Inc. (Eitan Medical)
    11709,  # Baxter International Inc. (Hillrom)
    11644,  # HILLROM / BAXTER
    11647,  # WELCH ALLYN / BAXTER
    11648,  # HILLROM / EARLYSENSE
    3436,   # HILL-ROM SERVICES PTE. LTD.
    3434,   # HILL-ROM, INC.
    3435,   # Hill-Rom de México, S. de R.L. de C.V.
    1445,   # WELCH ALLYN, INC.
    8310,   # Baxalta US Inc.
]

# Baxter's own document_type facet values, mapped onto this project's
# existing taxonomy where the correspondence is clean -- same "map an
# external doc_type where it's unambiguous, fall through to
# classify_document for the rest" pattern scripts/cache_ge_docportal.py's
# TYPE_MAP already uses for GE. Confirmed live 2026-08-10 against the
# API's own fq document_type facet list and the live DB CHECK constraint
# on catalog.device_asset_staging.asset_type.
BAXTER_DOC_TYPE_MAP = {
    "ifu-instructions-for-use": "IFU",
    "user-manual": "User Manual",
    "user-manual-(previous-versions)": "User Manual",
    "service-or-user-manual": "User Manual",
    "service-manual": "Service Manual",
    "installation-guide": "Installation Guide",
    "installation-or-assembly-instructions": "Installation Guide",
    "assembly-instructions": "Installation Guide",
    "get-started-guide": "Installation Guide",
    "specification-sheet": "Specification Sheet",
    "data-or-spec-sheets": "Specification Sheet",
    "declaration-of-conformity": "Compliance Certificate",
    "electromagnetic-compatibility-tables": "Compliance Certificate",
    "electromagnetic-compatibility---emc": "Compliance Certificate",
}


def _search_term(session, term):
    """Yields result dicts for one search term, capped per
    TIGHT_TOTAL_THRESHOLD/MAX_PAGES_IF_TIGHT. Dedupes by doc id across
    pages within this one term's walk -- the API's page param produces
    overlapping windows (see module docstring), so a naive page-by-page
    walk without this would re-yield the same document repeatedly."""
    seen_in_term = set()
    try:
        resp = session.get(API_URL, params={"q": term, "page": "1"}, timeout=15)
        data = resp.json()
    except Exception:
        return
    results = data.get("response", {}).get("docs", [])
    for r in results:
        if r.get("id") in seen_in_term:
            continue
        seen_in_term.add(r.get("id"))
        yield r

    total = int(data.get("response", {}).get("numFound", 0) or 0)
    if total <= TIGHT_TOTAL_THRESHOLD:
        for page in range(2, MAX_PAGES_IF_TIGHT + 1):
            if (page - 1) * RESULTS_PER_PAGE_STEP >= total:
                break
            try:
                resp = session.get(API_URL, params={"q": term, "page": str(page)}, timeout=15)
                data = resp.json()
            except Exception:
                continue
            for r in data.get("response", {}).get("docs", []):
                if r.get("id") in seen_in_term:
                    continue
                seen_in_term.add(r.get("id"))
                yield r


def _match_result(norm_term, r, term=None):
    """Returns (match_field, matched_value) if r matches norm_term, else
    None. Checked against title AND description -- Baxter's docs
    routinely carry the real SKU in `description` even when `title`
    doesn't mention it at all (confirmed live 2026-08-10: description=
    '901053 SureTemp 690/692 Thermometer' on a doc titled just 'Suretemp
    MDR Declaration of Conformity')."""
    title = r.get("title") or ""
    description = r.get("description") or ""
    if norm_term in normalize(title):
        return "title", title
    if norm_term in normalize(description):
        return "description", description
    return None


def _doc_id(r):
    return r.get("id")


def _doc_title(r):
    return r.get("title")


def _extra_fields(r):
    return {
        "path": r.get("path"),
        "description": r.get("description"),
        "document_type": r.get("document_type"),
    }


def _build_source_url(m):
    return f"{BASE_URL}{m['path']}"


def _download(m, session):
    """Returns the PDF bytes, or None on any failure -- non-200, a
    request exception, or a response that isn't really a PDF (magic-byte
    check, defensive against third-party mirror sites serving an HTML
    viewer instead of a raw file)."""
    return download_pdf(_build_source_url(m), session=session,
                         headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    """Prefer Baxter's own document_type facet (structured, more
    reliable than a keyword guess) where it maps cleanly; fall through to
    this project's classify_document on the title/path; final fallback
    matches Siemens' own "Specification Sheet" default for the handful of
    doc_type values (customer-letter, software-release-notes, ...) with
    no clean taxonomy home."""
    for t in (m.get("document_type") or []):
        if t in BAXTER_DOC_TYPE_MAP:
            return BAXTER_DOC_TYPE_MAP[t]
    result = classify_document(url=m.get("path"), title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="baxter",
    oem_ids=BAXTER_FAMILY_OEM_IDS,
    out_path=OUT_PATH,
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
    classification_method="baxter_doclib_verified_search",
    default_s3_prefix="baxter-hillrom",
)
