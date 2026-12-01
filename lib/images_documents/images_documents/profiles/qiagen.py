"""
QIAGEN GmbH (oem_id 2850) OemCrawlProfile -- Tier 2 (no per-query JSON
search API; crawl once). Discovered live 2026-08-19.

## The scout's "same-origin JSON endpoint" led nowhere real; QIAGEN's
## actual live JSON API (GeneGlobe) is a real API with ~0% catalog overlap

qiagen.com's product pages embed a client config blob naming a real,
unauthenticated JSON search API on a separate subdomain:

    POST https://geneglobe.qiagen.com/api/search/products/search
    Body: {"searchTerm": "<term>"}  (bare `q`/`term`/`query` fields
    confirmed live to 400 -- "Search term cannot be null.": the field
    must be named exactly `searchTerm`)

Confirmed live 2026-08-19 this genuinely works with no auth. But
GeneGlobe is QIAGEN's *custom assay design* ordering tool (siRNA,
PyroMark/QuantiTect primer assays, LNA PCR panels) -- confirmed live,
searching this catalog's real branded kit/instrument names ("QIAamp",
"QIAamp DSP", "QIAstat") returns 0 hits or a single "Private custom
product" placeholder, while generic biology terms ("virus", "kit") return
thousands of unrelated custom-assay SKUs. This is the same "real API,
wrong catalog" dead-end shape as the previous batch's Leica Biosystems --
not used here.

## The real document library: server-rendered "Kit Handbooks" on each
## product page, resolved through a predictable two-hop download URL

Confirmed live: every `/us/products/.../<slug>` page (796 of them, from
`sitemaps/sitemap-products.xml`) is Angular-Universal server-rendered
(the initial HTML, no JS execution needed) and embeds a resources
accordion with real anchors:

    <a class="resource__header-title" href="/us/resources/kithandbook/<doc-slug>"
       title="QIAamp DSP Virus Spin Kit Instructions for Use (Handbook)">

That resource landing page (also server-rendered) in turn embeds the
actual download link:

    https://www.qiagen.com/en-US/resources/download/KitHandbook/<doc-slug>

-- confirmed live this second URL serves a real `%PDF-`/`application/pdf`
file directly, no auth. `_download` does this two-hop resolve (candidate
carries the resource landing page URL; the download step fetches it once
to pull out the real `resources/download/...` href, then fetches that).
`discover_candidates` crawls all 796 `/us/` product pages once
(concurrently, `ThreadPoolExecutor` -- ~2s/page serially made a full
sweep impractically slow; same established pattern as
document_backfill_pipeline.py in this project) and yields one candidate
per "Kit Handbook"/"Brochure/Guide" resource link found, keyed off the
product page's own title for matching -- Certificates of Analysis and
Safety Data Sheets link to a shared search tool, not a per-product
document, and are filtered out.

Real-sample validation (2026-08-19, 15 devices from
catalog.device_details oem_id=2850): 6/15 devices matched >=1 real PDF
(QIAamp kits and QIAcuity consumables both had real, on-target Kit
Handbooks; several devices in this OEM's catalog, e.g. Proteinase K,
had no matching QIAGEN product page in this crawl).
"""
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 2850  # QIAGEN GmbH
OUT_PATH = confirmed_matches_path("qiagen")

SITEMAP_URL = "https://www.qiagen.com/sitemaps/sitemap-products.xml"
REQUEST_TIMEOUT = 20
MAX_WORKERS = 20

# Resource types confirmed live to be real per-product downloadable
# documents (vs. Certificates of Analysis / Safety Data Sheets, which
# link out to a shared lot-lookup tool, not a per-product PDF).
RESOURCE_TYPE_PATH_RE = re.compile(r'/us/resources/(kithandbook|brochureguide)/([^"]+)')
RESOURCE_ANCHOR_RE = re.compile(
    r'class="resource__header-title[^"]*"\s+href="(/us/resources/(?:kithandbook|brochureguide)/[^"]+)"\s+title="([^"]*)"'
)
DOWNLOAD_HREF_RE = re.compile(r'href="(https://www\.qiagen\.com/en-US/resources/download/[^"]+)"')

GENERIC_TOKENS = {
    "qiagen", "kit", "kits", "system", "systems", "for", "and", "the",
    "with", "instrument", "instruments",
}


def _fetch_sitemap_urls(session):
    try:
        resp = session.get(SITEMAP_URL, timeout=30)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    locs = re.findall(r"<loc>([^<]+)</loc>", resp.text)
    return [l for l in locs if "/us/products/" in l]


def _fetch_one_product_page(session, url):
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    body = resp.text
    title_match = re.search(r"<title>([^<]*)</title>", body)
    product_title = title_match.group(1) if title_match else url.rsplit("/", 1)[-1]
    out = []
    for href, title in RESOURCE_ANCHOR_RE.findall(body):
        out.append({
            "product_url": url,
            "product_title": product_title,
            "resource_url": "https://www.qiagen.com" + href,
            "resource_title": title,
        })
    return out


def _discover_candidates(session):
    urls = _fetch_sitemap_urls(session)
    print(f"qiagen: crawling {len(urls)} US product pages (concurrent, one-time)", flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(_fetch_one_product_page, session, u): u for u in urls}
        for i, fut in enumerate(as_completed(futures), 1):
            try:
                results.extend(fut.result())
            except Exception:
                continue
            if i % 100 == 0:
                print(f"  qiagen crawl: {i}/{len(urls)} product pages done", flush=True)
    print(f"qiagen: {len(results)} resource candidates found", flush=True)
    return results


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    haystack = _normalize(candidate["product_title"])

    for term in (model_number, model_name):
        if not term or not term.strip():
            continue
        norm_term = _normalize(term)
        if len(norm_term) >= 5 and norm_term in haystack:
            return {"search_term": term, "match_field": "product_title", "matched_value": candidate["product_title"]}

    device_tokens = (_tokenize(model_number) | _tokenize(model_name)) - GENERIC_TOKENS
    title_tokens = _tokenize(candidate["product_title"]) - GENERIC_TOKENS
    shared = {t for t in (device_tokens & title_tokens) if len(t) >= 5}
    if shared:
        return {"search_term": f"token:{sorted(shared)[0]}", "match_field": "product_title_token",
                "matched_value": candidate["product_title"]}
    return None


def _doc_id(c):
    return c["resource_url"]


def _doc_title(c):
    return c["resource_title"]


def _extra_fields(c):
    return {"product_url": c["product_url"], "product_title": c["product_title"], "resource_url": c["resource_url"]}


def _build_source_url(m):
    return m["resource_url"]


def _download(m, session):
    """Two-hop resolve -- see module docstring: the resource landing
    page embeds the real `resources/download/...` PDF href."""
    try:
        resp = session.get(m["resource_url"], timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    dl_match = DOWNLOAD_HREF_RE.search(resp.text)
    if not dl_match:
        return None
    return download_pdf(dl_match.group(1), session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    title_lower = (m.get("title") or "").lower()
    if "instructions for use" in title_lower or "handbook" in title_lower:
        return "IFU"
    result = classify_document(url=m["resource_url"], title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["resource_url"].rsplit("/", 1)[-1] + ".pdf"


PROFILE = OemCrawlProfile(
    name="qiagen",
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
    classification_method="qiagen_product_page_crawl",
    default_s3_prefix="qiagen",
)
