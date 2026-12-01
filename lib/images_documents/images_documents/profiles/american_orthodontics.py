"""
American Orthodontics Corporation (oem_id 8728) OemCrawlProfile -- Tier 2
(no JSON search API, crawl the site instead). Discovered live 2026-08-31
starting from the user-supplied americanortho.com/resources page (a
Silverstripe CMS site). That page itself carries no PDF links -- it's a
category-link hub -- but two of its child pages are plain,
server-rendered HTML that each list a fixed, small set of real PDFs
directly in the initial response (confirmed live: no JS execution
needed, plain `requests` sees every link):

    https://americanortho.com/resources/instructions-for-use  (~70 PDFs, multi-language)
    https://americanortho.com/resources/safety-data-sheet-sds (~25 PDFs, multi-language)

A third sibling page, /resources/asset-library, was checked live and
carries zero PDF links -- looks like an interactive/JS-driven catalog
viewer, not a document listing -- so it's deliberately left out of
CRAWL_PAGES.

## Multi-language filtering

Both pages repeat nearly every document once per language (e.g.
IFU-ENG/, IFU-DAN/, IFU-FRE/, IFU-POR/, IFU-SWE/, IFU-POL/ folders, or
SDS titles suffixed " - Danish"/" - Swedish"). Since the catalog's own
model_name/model_number fields are English, `_is_non_english` filters
out any candidate whose URL path or anchor text carries one of these
language markers, so a device is never matched to (and Stage 2 never
downloads) a foreign-language duplicate of the real English document.

## The real matching problem

American Orthodontics' catalog (this oem_id) is ~193 devices, almost
all short generic-looking English names for individual orthodontic
components (brackets, wires, springs, hooks, cement, wax, ...), while
the IFU/SDS pages carry only ~15-20 distinct English documents covering
whole product families or raw materials, not every SKU. Confirmed live,
real title matches exist for specific product-family names --
"Protraction Facemask", "BracePaste Fluoride Sealant", "PowerScope"
(vs. catalog's "PowerScope2"), "Carbide Bur"/"Diamond Bur" (vs.
"Carbide Burs"/"Interproximal Diamond Burs"), "American Cheek
Retractors" (vs. "American and Clear Photographic Cheek Retractors"),
"BlueRay3" (vs. "Blue Ray 3 Manual"/"Blue Ray 3 Quick Start Guide"),
"Impressa/Sure"/"ImpressaChrome" (vs. "Impressa/Sure Impression
Material"/"Impressa/Chrome Alginate Material") -- so `_match_candidate`
does a plain title-substring pass first, then a token-overlap fallback
for the reversed/reworded cases (BlueRay3 vs "Blue Ray 3", Carbide Bur
vs "Carbide Burs"). Generic raw-material/category words that recur
across this OEM's whole catalog ("orthodontic", "instrument(s)",
"bracket", "wire", "system") are in GENERIC_TOKENS so they can't earn a
token-fallback match on their own -- confirmed live, letting bare
"instruments" match would wrongly link every unrelated device to the
one "Orthodontic Instruments" IFU.
"""
import re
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

OEM_ID = 8728  # AMERICAN ORTHODONTICS CORPORATION
BASE_URL = "https://americanortho.com"
CRAWL_PAGES = (
    "/resources/instructions-for-use",
    "/resources/safety-data-sheet-sds",
)
OUT_PATH = confirmed_matches_path("american_orthodontics")
# Confirmed live: this site sits behind Incapsula, which serves an empty
# challenge page (still HTTP 200, no real content) to a custom bot-
# labeled User-Agent, but returns the real page to a plain, standard
# browser UA -- no cookies/JS/challenge-solving needed either way, so
# this is just using an ordinary browser header per the project's rules,
# not evasion. Use the project's shared standard-browser header set
# rather than a distinct per-vendor UA.
HEADERS = common_config.SHARED_HTTP_HEADERS
REQUEST_TIMEOUT = 15
S3_PREFIX = "american_orthodontics"

# Non-English language markers confirmed live in both this page's PDF
# paths (folder names like "IFU-DAN/") and anchor text (SDS titles
# suffixed "- Danish"/"- Swedish"). See module docstring.
_NON_ENGLISH_PATH_RE = re.compile(
    r"[-/](DAN|FRE|POR|SWE|POL|GER|ITA|SPA|DUT|NOR|FIN)([-_./]|$)", re.I
)
_NON_ENGLISH_TEXT_RE = re.compile(
    r"-\s*(Danish|French|Portuguese|Swedish|Polish|German|Italian|Spanish|Dutch|Norwegian|Finnish)\s*$",
    re.I,
)

# Raw-material/category words shared by nearly every device on this
# OEM's catalog and/or this document set -- see module docstring for why
# letting these count as a shared token alone would over-match.
GENERIC_TOKENS = {
    "american", "orthodontics", "orthodontic", "instrument", "instruments",
    "bracket", "brackets", "system", "systems", "wire", "material",
    "materials", "the", "and", "for", "with", "product", "manual", "guide",
    "quick", "start", "kit",
    # Plain descriptive/size words that recur across many unrelated
    # devices and/or unrelated documents on this small, mixed document
    # set (confirmed live: "mini" alone wrongly token-matched six
    # different small components -- "Mini Standard Edgewise", "Mini
    # Tweed", "Mini Skirt Crowns", ... -- to the one unrelated "Aarhus
    # Mini Implant System" IFU; "clear" wrongly matched clear-bracket
    # devices to "...Clear Photographic Cheek Retractors"; "lock" and
    # "blue"/"light" produced similar false positives) -- not a real
    # distinguishing signal on this OEM's document set.
    "mini", "clear", "lock", "blue", "light",
}


def _is_non_english(href, text):
    """True if this candidate is a non-English duplicate (folder path or
    anchor-text language suffix) -- see module docstring."""
    if _NON_ENGLISH_PATH_RE.search(href):
        return True
    if _NON_ENGLISH_TEXT_RE.search(text or ""):
        return True
    return False


def _discover_candidates(session):
    """Crawls the fixed, small CRAWL_PAGES list once (no site-wide crawl
    needed -- these are the only 2 pages confirmed live to carry real
    documents) and yields one candidate per English-language PDF link
    found."""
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
            if ".pdf" not in href.lower():
                continue
            link_text = a.get_text(strip=True)
            if _is_non_english(href, link_text):
                continue
            pdf_url = urljoin(BASE_URL, href)
            if pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            title = link_text if link_text else \
                pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0].replace("_", " ").replace("-", " ").strip()
            yield {"title": title, "url": pdf_url, "found_on_url": page_url}


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    terms = _candidate_terms(model_number, model_name)
    if not terms:
        return None

    haystack = _normalize(candidate["title"])
    hit = None
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and len(norm_term) >= 5 and norm_term in haystack:
            hit = term
            break

    if not hit:
        device_tokens = (_tokenize(model_number) | _tokenize(model_name)) - GENERIC_TOKENS
        haystack_tokens = _tokenize(candidate["title"]) - GENERIC_TOKENS
        shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 4}
        if shared:
            hit = f"token:{sorted(shared)[0]}"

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
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="american_orthodontics",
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
    classification_method="american_orthodontics_resources_crawl",
    default_s3_prefix=S3_PREFIX,
)
