"""
Grason-Stadler (GSI) OemCrawlProfile -- Tier 2 (no JSON search API, crawl
the site instead). Migrated verbatim from
scripts/grason_stadler_verify_matches.py +
scripts/grason_stadler_download_scan_upload.py -- no behavior change,
except that Stage 2 now goes through the shared
oem_api_pipeline.process_match (previously its own byte-identical copy),
which means the staged `reasons` text is now the same generic
"search_term=... matched <field>=..." shape every other profile uses,
instead of GS's own bespoke "matched_term=... against product ..."
wording -- a deliberate, called-out consequence of sharing Stage 2, not
an accident (the actual matched_term/product_name values are unchanged,
just reworded).

Crawls grason-stadler.com's public product pages (audiometers,
tympanometers, oae, evoked-potentials, otoscope, software), extracts each
product's name and any public PDF document links found on its page, and
matches those products against MassRx's device catalog for
Grason-Stadler (oem_id 11711).

Plain `requests` -- no headless browser needed. Confirmed live 2026-08-11
that these product pages are server-rendered HTML with the PDF links
directly present in the initial response (unlike Mirion, which
Cloudflare-blocks headless/non-browser requests entirely, and unlike this
same site's deeper technical documentation, which sits behind a Seismic
distributor login at grasonstadler.seismic.com -- out of scope per
docs/PRODUCTION_PLAN.md 2.2 "Any authentication-gated, paywalled, or
login-required source"). Only the two public per-product asset types
(BROCHURE, datasheet) are in scope; the shared
"gsi_product_portfolio_*.pdf" catalog PDF that appears on every product
page is filtered out since it isn't tied to one device.
"""
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import candidate_terms as _candidate_terms
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 11711  # Grason-Stadler (GSI)
BASE_URL = "https://grason-stadler.com"
CATEGORY_PATHS = (
    "/products/audiometers",
    "/products/tympanometers",
    "/products/oae",
    "/products/evoked-potentials",
    "/products/otoscope",
    "/products/software",
)
OUT_PATH = confirmed_matches_path("grason_stadler")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "grason-stadler"

# Not a per-device document -- a shared, all-products marketing catalog
# that appears identically on every product page. Filtered out so it
# doesn't get (mis)attributed to whichever device happens to be checked
# first.
SKIP_FILENAME_KEYWORDS = ("product_portfolio", "portfolio", "catalog")

# Words too generic to count as a distinguishing match on their own --
# every audiometer/tympanometer product page and every catalog model_name
# in this device family carries several of these, so requiring a shared
# GENERIC_TOKENS word alone would match every product to every device.
GENERIC_TOKENS = {
    "gsi", "clinical", "audiometer", "tympanometer", "system", "device",
    "medical", "diagnostic", "pro", "grason", "stadler", "with",
}


def _title_from_filename(url):
    """Derives a human-readable title from a document's filename slug,
    e.g. "gsi_pello_brochure_502a5a58a7.pdf" -> "Gsi Pello Brochure".
    These PDFs have no reliable anchor text (confirmed live: most link
    tags around them have empty text -- only the first "BROCHURE" link on
    a page carries a label), so the filename is the only per-document
    signal available. Strips the trailing hex hash Strapi appends to
    every asset filename."""
    name = url.rsplit("/", 1)[-1]
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"_[0-9a-f]{8,}$", "", name)  # trailing content hash
    return name.replace("_", " ").replace("-", " ").strip().title()


def _discover_products(session):
    """Crawls each product category listing page, follows every distinct
    product detail page linked from it, and returns a list of
    {product_name, product_url, match_haystack, documents: [{title, url}]}
    dicts. De-dupes product URLs across categories (e.g. GSI 39 is
    cross-listed under both audiometers and tympanometers)."""
    import time

    seen_urls = set()
    products = []

    for cat_path in CATEGORY_PATHS:
        cat_url = urljoin(BASE_URL, cat_path)
        try:
            resp = session.get(cat_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            print(f"category {cat_path}: request failed ({exc}), skipping", flush=True)
            continue
        if resp.status_code != 200:
            print(f"category {cat_path}: HTTP {resp.status_code}, skipping", flush=True)
            continue

        soup = BeautifulSoup(resp.text, "lxml")
        product_urls = set()
        prefix = cat_url + "/"
        for a in soup.find_all("a", href=True):
            full = urljoin(BASE_URL, a["href"])
            if full.startswith(prefix) and full != cat_url:
                product_urls.add(full.split("?")[0].split("#")[0])

        for product_url in sorted(product_urls):
            if product_url in seen_urls:
                continue
            seen_urls.add(product_url)
            time.sleep(0.3)  # polite pacing between product-page fetches

            try:
                presp = session.get(product_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            except requests.RequestException as exc:
                print(f"  {product_url}: request failed ({exc}), skipping", flush=True)
                continue
            if presp.status_code != 200:
                continue

            psoup = BeautifulSoup(presp.text, "lxml")
            # The page's <h1> is a generic category tagline, not the
            # product name (confirmed live: gsi-pello's <h1> is "Mid-Level
            # Audiometer") -- the real product identifier only reliably
            # shows up in <title>. Combine title + h1 + url slug into one
            # matching haystack so the matcher has every signal available
            # regardless of which field actually carries the identifying
            # word for a given product.
            h1 = psoup.find("h1")
            page_title = psoup.title.get_text(strip=True) if psoup.title else ""
            product_name = page_title or (h1.get_text(strip=True) if h1 else product_url.rsplit("/", 1)[-1])
            match_haystack = " ".join(filter(None, [
                page_title,
                h1.get_text(strip=True) if h1 else "",
                product_url,
            ]))

            seen_pdf_urls = set()
            documents = []
            for a in psoup.find_all("a", href=True):
                href = a["href"]
                if ".pdf" not in href.lower():
                    continue
                pdf_url = urljoin(BASE_URL, href)
                if pdf_url in seen_pdf_urls:
                    continue
                filename = pdf_url.rsplit("/", 1)[-1].lower()
                if any(kw in filename for kw in SKIP_FILENAME_KEYWORDS):
                    continue
                seen_pdf_urls.add(pdf_url)
                link_text = a.get_text(strip=True)
                documents.append({
                    "title": link_text if link_text else _title_from_filename(pdf_url),
                    "url": pdf_url,
                })

            if documents:
                products.append({
                    "product_name": product_name,
                    "product_url": product_url,
                    "match_haystack": match_haystack,
                    "documents": documents,
                })

    return products


def _discover_candidates(session):
    """Flattens _discover_products' nested {product: [documents]} shape
    into one candidate dict per (product, document) pair -- the shape the
    generic oem_crawl_search engine expects. Every document found on a
    matched product is still included, exactly as the original script's
    match_products_to_devices did."""
    for product in _discover_products(session):
        for doc in product["documents"]:
            yield {
                "product_name": product["product_name"],
                "product_url": product["product_url"],
                "match_haystack": product["match_haystack"],
                "title": doc["title"],
                "url": doc["url"],
            }


def _match_candidate(device, candidate):
    """Two passes, in order:
      1. Whole-normalized-term substring match (model_number or
         model_name against product_name+product_url) -- cheap and
         precise when it works.
      2. Token-overlap fallback: pass 1 alone misses real matches here --
         catalog model_name is often a full marketing name ("GSI Pello
         (TM) Clinical Audiometer") while the product page's only
         identifying text is a short, differently-phrased title
         ("Diagnostic Audiometer | Pello | Grason-Stadler"), so neither
         string is a substring of the other even though they clearly name
         the same product. Falls back to checking whether
         model_number/model_name and match_haystack share at least one
         *non-generic* word (>=4 chars, not in GENERIC_TOKENS)."""
    model_number, model_name = device["model_number"], device["model_name"]
    terms = _candidate_terms(model_number, model_name)
    if not terms:
        return None

    haystack = _normalize(candidate["product_name"] + " " + candidate["product_url"])
    hit = None
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and norm_term in haystack:
            hit = term
            break

    if not hit:
        device_tokens = _tokenize(model_number) | _tokenize(model_name)
        haystack_tokens = _tokenize(candidate["match_haystack"])
        shared = {t for t in (device_tokens & haystack_tokens)
                  if len(t) >= 4 and t not in GENERIC_TOKENS}
        if shared:
            hit = f"token:{sorted(shared)[0]}"

    if not hit:
        return None

    return {"search_term": hit, "match_field": "product_match", "matched_value": hit}


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {
        "product_name": c["product_name"],
        "product_url": c["product_url"],
        "found_on_url": c["product_url"],
    }


def _build_source_url(m):
    return m["document_id"]  # == candidate["url"], the direct PDF asset URL


def _download(m, session):
    """A public, ungated Azure blob storage asset -- confirmed live
    2026-08-11 these resolve directly with no auth needed. Same
    magic-byte %PDF- defensive check as baxter.py's download, since this
    is also a direct third-party asset URL rather than an API endpoint
    guaranteed to serve PDFs."""
    return download_pdf(_build_source_url(m), session=session, headers=HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["document_id"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["document_id"].rsplit("/", 1)[-1]  # filename, same as the original script's doc_key


PROFILE = OemCrawlProfile(
    name="grason_stadler",
    oem_ids=[OEM_ID],
    out_path=OUT_PATH,
    discover_candidates=_discover_candidates,
    match_candidate=_match_candidate,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=10,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="grason_stadler_product_page",
    default_s3_prefix=S3_PREFIX,
)
