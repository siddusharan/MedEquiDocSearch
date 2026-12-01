"""
Corin Ltd (oem_id 2078) OemCrawlProfile -- Tier 2 (no per-query JSON
search API; crawl once). Discovered live 2026-08-19.

## No JSON search API found -- coringroup.com is a small, plain
## Silverstripe CMS site with product PDFs server-rendered directly

`meta name="generator" content="Silverstripe CMS 4.13"` confirmed live
on every product page. No Coveo/Algolia/custom search layer, no `wp-json`
(404). What the scout's scan likely flagged is boilerplate same-origin
JSON (analytics/consent), not a document API -- there isn't one here.

## The real document library: ~34 healthcare-professional product pages,
## each server-rendering its own PDF links directly in the initial HTML

Confirmed live: `sitemap.xml` (via the one `SilverStripe-CMS-Model-
SiteTree` sub-sitemap) lists every `/healthcare-professionals/products/
<slug>/` page -- only ~34 of them, one per Corin product line
(trinity-evo, apolloknee, bipolar-i, icona, metafix, mobilit-cup,
trifit-cf, unity-knee, ...), each a strong, direct name match to this
catalog's own device model_names (Trinity EVO, Apollo Knee, ApolloHipX,
Corin BiPolar-i, Icona Hip Stem, Metafix Hip Stem, MobiliT Cup, Corin
TriFit CF Hip Stem, Unity Total Knee System). Every page's `<a
href="...pdf">` links (operative technique guides, product flyers, in
several cases per-language revisions) are present in the plain
`requests` response -- no JS execution needed. Small enough (~34 pages)
to crawl in full up front, same one-time-crawl shape as
profiles/grason_stadler.py.

Real-sample validation (2026-08-19, 15 devices from
catalog.device_details oem_id=2078): 11/15 devices matched >=1 real PDF.
"""
import re
from urllib.parse import urljoin

import requests

from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 2078  # CORIN LTD
BASE_URL = "https://www.coringroup.com"
SITEMAP_URL = BASE_URL + "/sitemap.xml/sitemap/SilverStripe-CMS-Model-SiteTree/1"
OUT_PATH = confirmed_matches_path("corin")
REQUEST_TIMEOUT = 20

GENERIC_TOKENS = {
    "corin", "hip", "knee", "system", "systems", "total", "cementless",
    "replacement", "arthroplasty", "stem", "cup", "the", "and", "for", "with",
    # Confirmed live 2026-08-19: broad enough across Corin's own product
    # lines that a bare shared hit alone produced a wrong-product match
    # (an "HLS Noetos Revision" device matching "APEX Revision Femur
    # Surgical Technique" on "revision" alone -- an unrelated product).
    "revision", "surgical", "technique", "femur", "femoral", "primary",
}


def _fetch_product_urls(session):
    try:
        resp = session.get(SITEMAP_URL, timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    locs = re.findall(r"<loc>([^<]+)</loc>", resp.text)
    prefix = BASE_URL + "/healthcare-professionals/products/"
    return [l for l in locs if l.startswith(prefix) and l.rstrip("/") != prefix.rstrip("/")]


def _discover_candidates(session):
    urls = _fetch_product_urls(session)
    print(f"corin: crawling {len(urls)} product pages (one-time)", flush=True)
    for url in urls:
        try:
            resp = session.get(url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException:
            continue
        if resp.status_code != 200:
            continue
        body = resp.text
        h1_match = re.search(r"<h1[^>]*>([^<]+)</h1>", body)
        product_name = h1_match.group(1).strip() if h1_match else url.rstrip("/").rsplit("/", 1)[-1]
        seen_pdfs = set()
        for href in re.findall(r'href="([^"]+\.pdf[^"]*)"', body, re.IGNORECASE):
            pdf_url = urljoin(url, href)
            if pdf_url in seen_pdfs:
                continue
            seen_pdfs.add(pdf_url)
            filename = pdf_url.rsplit("/", 1)[-1]
            yield {
                "product_url": url,
                "product_name": product_name,
                "pdf_url": pdf_url,
                "pdf_title": re.sub(r"\.pdf$", "", filename, flags=re.IGNORECASE).replace("-", " ").replace("_", " "),
            }


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    haystack = _normalize(candidate["product_name"] + " " + candidate["product_url"])

    for term in (model_name, model_number):
        if not term or not term.strip():
            continue
        norm_term = _normalize(term)
        if len(norm_term) >= 4 and norm_term in haystack:
            return {"search_term": term, "match_field": "product_match", "matched_value": term}

    device_tokens = (_tokenize(model_name) | _tokenize(model_number)) - GENERIC_TOKENS
    haystack_tokens = _tokenize(candidate["product_name"] + " " + candidate["product_url"]) - GENERIC_TOKENS
    shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 4}
    if shared:
        return {"search_term": f"token:{sorted(shared)[0]}", "match_field": "product_match",
                "matched_value": sorted(shared)[0]}
    return None


def _doc_id(c):
    return c["pdf_url"]


def _doc_title(c):
    return c["pdf_title"]


def _extra_fields(c):
    return {"product_url": c["product_url"], "product_name": c["product_name"], "pdf_url": c["pdf_url"]}


def _build_source_url(m):
    return m["pdf_url"]


def _download(m, session):
    return download_pdf(m["pdf_url"], session=session, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)


def _classify(m):
    result = classify_document(url=m["pdf_url"], title=m.get("title"))
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["pdf_url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="corin",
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
    classification_method="corin_product_page_crawl",
    default_s3_prefix="corin",
)
