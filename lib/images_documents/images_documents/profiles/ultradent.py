"""
Ultradent Products, Inc. (oem_id 1333) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-08-31 starting
from the user-supplied ultradent.com/support page (redirects to
www.ultradent.com/support), which links out to two document-listing
pages under /resources -- both plain, server-rendered HTML with the full
document set present in the initial response (confirmed live: no JS
execution needed, plain `requests` sees every link):

    https://www.ultradent.com/resources/product-instructions  (~139 PDFs,
        hosted on Contentful's asset CDN, assets.ctfassets.net)
    https://www.ultradent.com/resources/safety-data-sheets     (~125 SDS
        documents, served through the site's own /Resources/GetSds?key=...
        redirector -- confirmed live with a plain HEAD request: 200,
        content-type application/pdf, a real inline PDF, no auth/session
        needed beyond the site's ordinary cookies)

A third resources page, /resources/certifications, was checked live and
carries only 3 PDFs (ISO/MDSAP quality-system certificates, not
per-product documents) -- deliberately left out of CRAWL_PAGES since
those wouldn't correctly match any specific device row.

## What was found (confirmed live 2026-08-31)

Both pages list documents by real product/family name with trademark
symbols intact ("VALO(TM) X LED Curing Light", "Thermo Clone(TM) VPS
Impression Material", "Omni-Matrix(TM) Original Disposable Retainer and
Matrix", ...) -- this catalog's own model_name field uses the same
family names without the trademark noise ("Thermo Clone VPS", "VALO",
"Omni-Matrix"), so a straightforward title-substring pass against a
normalized (lowercased, alnum-only) title catches the overwhelming
majority of real matches directly; a token-overlap fallback (same shape
as dentium.py/philips.py) catches the reordered/partial cases (e.g.
"ChlorCid V" vs. "ChlorCid(TM) - ChlorCid(TM) X - ViscoStat(TM)").

## The real matching problem

This catalog is mostly named consumable/instrument families (tips,
syringes, cements, whitening trays) -- a handful of very short generic
words ("tip", "syringe", "kit", "gel", "cement", "plus", "clear",
"micro", "mini") recur across dozens of unrelated devices and dozens of
unrelated documents, so GENERIC_TOKENS excludes them from the
token-overlap fallback the same way dentium.py excludes "abutment" --
confirmed live, letting "micro" or "tip" alone count as a shared token
wrongly links devices like "Micro Applicator" to "Micro 20 Gauge FX Tip"
even though they're unrelated products.
"""
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.matching_helpers import (
    candidate_terms as _candidate_terms,
    confidence_for as _confidence_for,
    normalize as _normalize,
    tokenize as _tokenize,
)
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 1333  # ULTRADENT PRODUCTS, INC.
BASE_URL = "https://www.ultradent.com"
CRAWL_PAGES = (
    "/resources/product-instructions",
    "/resources/safety-data-sheets",
)
OUT_PATH = confirmed_matches_path("ultradent")
HEADERS = common_config.SHARED_HTTP_HEADERS
REQUEST_TIMEOUT = 20
S3_PREFIX = "ultradent"

# Short, generic consumable/instrument words shared by dozens of
# unrelated devices and documents in this catalog -- see module
# docstring for why letting these count as a shared token alone would
# over-match (confirmed live: "micro"/"tip" alone wrongly linked "Micro
# Applicator" to "Micro 20 Gauge FX Tip").
GENERIC_TOKENS = {
    "ultradent", "the", "and", "for", "with", "kit", "kits", "tip", "tips",
    "micro", "mini", "plus", "clear", "gel", "syringe", "cement", "system",
    "systems", "guide", "card", "insert", "refill", "material", "materials",
    "composite", "us", "sheet", "of",
    # "Opal" is a whole sub-brand family covering >10 unrelated product
    # lines here (Opal Band, Opal Bond, Opal Etch, OpalDam, Opalustre,
    # OpalCups, Opal Seal, ...) -- confirmed live, letting bare "opal"
    # count as a shared token wrongly linked e.g. "Opal Band" (an
    # orthodontic cement) to "Opal by Opalescence 35% Mint" (a whitening
    # gel), an unrelated product. Exact substring matches like "Opal
    # Band" against "Opal(TM) Band(TM) Cement ..." still work fine --
    # this only removes the bare-brand token-overlap fallback.
    "opal",
}


def _is_valid_pdf_href(href):
    return ".pdf" in href.lower() or href.startswith("/Resources/GetSds")


def _discover_candidates(session):
    """Crawls the fixed, small CRAWL_PAGES list once (no site-wide crawl
    needed -- these are the 2 pages confirmed live to carry real
    documents) and yields one candidate per document link found."""
    seen_urls = set()
    for path in CRAWL_PAGES:
        page_url = urljoin(BASE_URL, path)
        try:
            resp = session.get(page_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            print(f"page {path}: request failed ({exc}), skipping", flush=True)
            continue
        if resp.status_code != 200:
            print(f"page {path}: HTTP {resp.status_code}, skipping", flush=True)
            continue

        soup = BeautifulSoup(resp.text, "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if not _is_valid_pdf_href(href):
                continue
            doc_url = href if href.startswith("http") else urljoin(BASE_URL, href.lstrip("/") if href.startswith("//") else href)
            if href.startswith("//"):
                doc_url = "https:" + href
            if doc_url in seen_urls:
                continue
            seen_urls.add(doc_url)
            link_text = a.get_text(strip=True)
            title = link_text if link_text else doc_url.rsplit("/", 1)[-1]
            yield {"title": title, "url": doc_url, "found_on_url": page_url}


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    terms = _candidate_terms(model_number, model_name)
    if not terms:
        return None

    haystack = _normalize(candidate["title"])
    hit = None
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and len(norm_term) >= 4 and norm_term in haystack:
            hit = term
            break

    if not hit:
        # This OEM's catalog is dominated by short, plain-English
        # descriptor words ("universal", "cordless", "flow", "blue",
        # "matrix", "restorative", "resin", ...) that recur across many
        # unrelated product families and unrelated documents alike --
        # confirmed live, a *single* shared non-generic token wrongly
        # linked e.g. "Class II Restorative Kit" to an unrelated
        # "...Restorative Resin" IFU, or "Ultrapro TX Cordless" to an
        # unrelated "VALO Cordless LED Curing Light". Requiring **two**
        # independently-shared non-generic tokens (not just one) is a
        # stronger conservative bar that still catches real reordered/
        # partial matches (e.g. multi-word family names) while rejecting
        # single-word coincidental overlap.
        device_tokens = (_tokenize(model_number) | _tokenize(model_name)) - GENERIC_TOKENS
        haystack_tokens = _tokenize(candidate["title"]) - GENERIC_TOKENS
        shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 4}
        if len(shared) >= 2:
            hit = f"token:{'+'.join(sorted(shared)[:2])}"

    if not hit:
        return None

    return {"search_term": hit, "match_field": "title_match", "matched_value": hit,
            "confidence": _confidence_for(hit)}


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {"url": c["url"], "found_on_url": c["found_on_url"]}


def _build_source_url(m):
    return m["url"]


def _download(m, session):
    return download_pdf(m["url"], session=session, headers=HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["url"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    """GetSds URLs carry no filename in the path (just a `key` query
    param), unlike the Contentful asset URLs -- fall back to a
    filesystem-safe slug of the title plus a stable suffix from the key
    so two different SDS documents never collide on the same S3 key."""
    if "/Resources/GetSds" in m["url"]:
        key = m["url"].rsplit("key=", 1)[-1]
        safe = "".join(c if c.isalnum() else "_" for c in key)[:60]
        return f"sds_{safe}.pdf"
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="ultradent",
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
    classification_method="ultradent_resources_crawl",
    default_s3_prefix=S3_PREFIX,
)
