"""
Sunset Healthcare Solutions, Inc. (oem_id 4854) OemApiProfile -- Tier 1
(JSON search API). Discovered live 2026-08-31 starting from the
user-supplied https://sunsethcs.com/resources page.

## What was found (confirmed live 2026-08-31)

sunsethcs.com is a WooCommerce store. Its /resources page itself only
carries two generic PDFs (a repair-parts compatibility flyer and a full
product catalog) -- not per-device documentation -- but the site exposes
WooCommerce's own public "Store API" at:

    GET https://sunsethcs.com/wp-json/wc/store/v1/products?sku=<SKU>

confirmed live with a plain, cookie-less `requests.Session()` (no auth,
no browser) despite the domain sitting behind Cloudflare -- that
protection isn't gating this specific read-only endpoint. `?sku=` does an
**exact** SKU match (confirmed live: `?sku=RES240` returns exactly the
one product whose sku field is "RES240", not a fuzzy/partial search --
`?search=` text search does NOT reliably find products by bare SKU, so
this profile always queries `?sku=`, never `?search=`). Per this
project's hard "no bot evasion" rule, this relies on that as-observed,
unprotected behavior and does nothing to work around Cloudflare if that
ever changes.

The catalog's own model_number is this OEM's real product SKU (confirmed
live: sample SKUs like "RES010", "BF2200", "DIALAN001" round-trip exactly
through `?sku=`). Roughly 40% of this OEM's device rows have a live
WooCommerce product at all (confirmed live on a random 40-device sample:
17/40) -- the rest are repair-part/internal SKUs sold only as line items
inside a larger kit, with no own product page. Of the devices that DO
have a live product, its `description` HTML field embeds the product's
real IFU/spec-sheet/flyer PDF links directly (confirmed live: RES010 ->
"RES010-IFU-00022-REV-2-02.pdf" + "SunsetHCS-Firesafe.pdf"; RES5102 ->
"RES5102-IFU-REV-1-03.pdf"; ...) -- about 40% of the products that exist
also carry at least one PDF link this way (confirmed live: 7/17 in the
same sample), i.e. roughly 15-18% of this OEM's whole device population
overall.

## Why every match here is "high" confidence, no family-word fallback

Unlike a fuzzy family-word or token-overlap match, `?sku=<model_number>`
is an *exact* server-side identifier match -- if the API returns a
product at all, the catalog's own model_number is that product's real
SKU, not a guessed substring (same class of certainty as Baxter's/
Dentium's model_number-substring "high" case, just verified server-side
instead of client-side). There's no useful weaker fallback to try: this
OEM's model_names are generic category descriptions ("CPAP Filter",
"Repair Parts") shared by hundreds of unrelated devices, so a family-word
search on model_name the way philips.py/crest_healthcare.py do would
produce nothing but false positives -- deliberately not attempted here.
"""
import re

import requests

from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 4854  # SUNSET HEALTHCARE SOLUTIONS, INC.
API_URL = "https://sunsethcs.com/wp-json/wc/store/v1/products"
OUT_PATH = confirmed_matches_path("sunset_healthcare")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "sunset_healthcare"

PDF_HREF_RE = re.compile(r'<a[^>]+href="([^"]+\.pdf)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")


def _candidate_terms(model_number, model_name):
    """Only the catalog's own model_number is a useful search term here
    -- see module docstring for why a model_name/family-word fallback
    would be pure noise on this OEM's generic category-style model_names."""
    if model_number and model_number.strip():
        return [model_number.strip()]
    return []


def _search_term(session, term):
    """One exact-SKU lookup per device (see module docstring for why
    `?sku=`, not `?search=`), yielding one synthetic candidate per PDF
    link embedded in the matched product's description HTML -- there is
    no per-document endpoint here, so this profile flattens the one
    product response into however many PDF candidates it actually
    contains (zero, one, or several)."""
    try:
        resp = session.get(API_URL, headers=HEADERS, params={"sku": term}, timeout=REQUEST_TIMEOUT)
        products = resp.json()
    except Exception:
        return
    if not isinstance(products, list):
        return
    for product in products:
        if (product.get("sku") or "").strip().upper() != term.strip().upper():
            continue  # defensive -- ?sku= is documented exact-match, but don't trust silently
        desc = product.get("description") or ""
        for pdf_url, link_html in PDF_HREF_RE.findall(desc):
            link_text = TAG_RE.sub("", link_html).strip()
            title = link_text if link_text else pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0]
            yield {
                "url": pdf_url, "title": title,
                "product_sku": product.get("sku"), "product_name": product.get("name"),
                "product_permalink": product.get("permalink"),
            }


def _match_result(norm_term, r, term=None):
    """Always "high" -- `_search_term` already scoped this candidate to
    an exact `?sku=<model_number>` product match server-side (a real,
    specific identifier match, not a guessed substring); see module
    docstring."""
    return "sku", r.get("product_sku"), "high"


def _doc_id(r):
    return r["url"]


def _doc_title(r):
    return r["title"]


def _extra_fields(r):
    return {
        "url": r["url"], "product_name": r.get("product_name"),
        "product_permalink": r.get("product_permalink"),
    }


def _build_source_url(m):
    return m["url"]


def _download(m, session):
    return download_pdf(m["url"], session=session, headers=HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["url"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemApiProfile(
    name="sunset_healthcare",
    oem_ids=[OEM_ID],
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
    classification_method="sunset_healthcare_wc_store_api_sku_lookup",
    default_s3_prefix=S3_PREFIX,
)
