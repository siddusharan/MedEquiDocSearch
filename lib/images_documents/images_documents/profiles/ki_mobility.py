"""
Ki Mobility, LLC (oem_id 6646) OemCrawlProfile -- Tier 2 (no JSON search
API, crawl the site instead). Discovered live 2026-08-20: kimobility.com's
root domain is a region-selection landing page (a plain "Please Select
Your Region Below" splash, no document content of its own); following the
"United States of America" region link (`regionSelection.action?
region=en-US`) lands on the real US site, whose nav exposes two document
pages with plain, server-rendered PDF listings -- no JS execution, no
session/cookie needed (confirmed live: identical PDF set with or without
carrying the region-selection cookie forward):

    https://www.kimobility.com/UserInstructionManuals.action  (owner's manuals, ~37 products x 2-7 languages each)
    https://www.kimobility.com/technicalManuals.action         (13 technical/service manuals)

## What was found (confirmed live 2026-08-20)

Both pages list real, on-target PDFs directly by product, hosted on a
separate asset host (`www2.kimobility.com`). Several catalog rows for
this OEM match directly and unambiguously: "Tyke" (owner's manual +
technical manual both present), "Starlock"/"Star Lock" (Starlock-Eng-
Spa.pdf), "Klaxon"/"Twist" (Klaxon-Eng-Spa.pdf), and "Axiom Air LTE"/
"XLTE1818" (AirLTE-Eng-Spa.pdf) -- confirmed live, these are real owner's
manual PDFs, not generic marketing pages. The bulk of this OEM's catalog
rows are terse Axiom seating-system variant codes (model_number "ASP"/
"ACS"/"AXPL"/"SPF"/"P"/"S"/"SPV"/"G", model_name "AXIOM"/"Axiom Custom
Seating"/"Axiom Back"/etc.) matched against manual filenames like
"Axiom-AS_ASP-Eng-Spa.pdf"/"Axiom-CS-Eng-Spa.pdf"/"Axiom-GSP-Eng-Spa.pdf"
-- the filename, not the on-page product-name label (which is often just
"Catalyst5"-style shorthand), is what actually carries these short
variant codes, so `match_haystack` below combines both.

## Two structurally different listing markups on the two pages

`UserInstructionManuals.action` renders one `<div class="UIMContainer">`
per product with a `.productName` label and a `.UIMLinks` block of
`<a>` tags labeled by language ("English", "German", ...) --
`_parse_uim_page` keeps only the English-labeled link per product, since
this project only stages English-language documents.
`technicalManuals.action` renders one `<div class="tile">` per product
instead, with the product name in a `[class*=Header]` span and the PDF
link's href HTML-escaped (backslash-escaped slashes rather than plain `//www2...`) --
`_parse_tech_page` unescapes that before resolving the URL.
"""
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import candidate_terms as _candidate_terms
from images_documents.matching_helpers import confidence_for as _confidence_for
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _shared_tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 6646  # KI MOBILITY, LLC
BASE_URL = "https://www.kimobility.com"
UIM_URL = "https://www.kimobility.com/UserInstructionManuals.action"
TECH_URL = "https://www.kimobility.com/technicalManuals.action"
OUT_PATH = confirmed_matches_path("ki_mobility")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "ki_mobility"

# "axiom" is the brand family shared by most of this OEM's catalog rows
# (see module docstring) -- letting it count as a shared token alone
# would match every Axiom variant device to every Axiom manual PDF, so
# it's excluded from the token-overlap fallback same as Dentium's
# "abutment"/Grason-Stadler's own GENERIC_TOKENS pattern.
GENERIC_TOKENS = {
    "ki", "mobility", "axiom", "wheelchair", "wheelchairs", "the", "and",
    "for", "with", "eng", "spa", "spanish", "english", "manual", "tech",
    "technical", "owners", "owner",
}


def _tokenize(s):
    # min_len=2 (vs. the shared default of 3): this OEM's Axiom variant
    # codes ("ASP"/"ALX"/...) are short -- see module docstring.
    return _shared_tokenize(s, min_len=2)


def _filename_stem(pdf_url):
    name = pdf_url.rsplit("/", 1)[-1].split("#")[0]
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    return name.replace("_", " ").replace("-", " ")


def _parse_uim_page(html):
    soup = BeautifulSoup(html, "lxml")
    out = []
    for container in soup.select("div.UIMContainer"):
        name_el = container.select_one(".productName")
        product_name = name_el.get_text(strip=True) if name_el else ""
        for a in container.select(".UIMLinks a[href]"):
            if a.get_text(strip=True).lower() != "english":
                continue  # this project only stages English-language documents
            href = a["href"]
            if ".pdf" not in href.lower():
                continue
            pdf_url = urljoin(BASE_URL, href.split("#")[0])
            out.append({"product_name": product_name, "url": pdf_url})
    return out


def _parse_tech_page(html):
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tile in soup.select("div.tile"):
        header = tile.select_one("[class*=Header]")
        product_name = header.get_text(strip=True) if header else ""
        a = tile.select_one("a[href*='.pdf']")
        if not a:
            continue
        href = a["href"].replace("\\/", "/")
        pdf_url = urljoin(BASE_URL, href.split("#")[0])
        out.append({"product_name": product_name, "url": pdf_url})
    return out


def _discover_candidates(session):
    seen_urls = set()
    for page_url, parser, doc_kind in ((UIM_URL, _parse_uim_page, "Owner's Manual"),
                                        (TECH_URL, _parse_tech_page, "Technical Manual")):
        try:
            resp = session.get(page_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            print(f"  {page_url}: request failed ({exc}), skipping", flush=True)
            continue
        if resp.status_code != 200:
            print(f"  {page_url}: HTTP {resp.status_code}, skipping", flush=True)
            continue

        for entry in parser(resp.text):
            pdf_url = entry["url"]
            if pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            stem = _filename_stem(pdf_url)
            title = f"{entry['product_name']} {doc_kind}".strip() if entry["product_name"] else f"{stem} {doc_kind}"
            yield {
                "title": title,
                "url": pdf_url,
                "found_on_url": page_url,
                "product_name": entry["product_name"],
                "match_haystack": f"{entry['product_name']} {stem}",
                "doc_kind": doc_kind,
            }


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    terms = _candidate_terms(model_number, model_name)
    if not terms:
        return None

    haystack = _normalize(candidate["match_haystack"])
    hit = None
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and len(norm_term) >= 3 and norm_term in haystack:
            hit = term
            break

    if not hit:
        device_tokens = (_tokenize(model_number) | _tokenize(model_name)) - GENERIC_TOKENS
        haystack_tokens = _tokenize(candidate["match_haystack"]) - GENERIC_TOKENS
        shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 3}
        if shared:
            hit = f"token:{sorted(shared)[0]}"

    if not hit:
        return None

    return {"search_term": hit, "match_field": "manual_listing_match", "matched_value": hit,
            "confidence": _confidence_for(hit)}


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {"url": c["url"], "found_on_url": c["found_on_url"], "product_name": c["product_name"],
            "doc_kind": c["doc_kind"]}


def _build_source_url(m):
    return m["url"]


def _download(m, session):
    return download_pdf(m["url"], session=session, headers=HEADERS, timeout=30)


def _classify(m):
    if m.get("doc_kind") == "Technical Manual":
        return "Service Manual"
    result = classify_document(url=m["url"], title=m["title"])
    return result[0] if result else "User Manual"


def _s3_key_for(m):
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="ki_mobility",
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
    classification_method="ki_mobility_manuals_page_crawl",
    default_s3_prefix=S3_PREFIX,
)
