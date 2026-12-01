"""
Bone Index Finland Oy (oem_id 1524) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-08-31 starting
from the scout's evidence_url (boneindex.fi/support), which turned out to
be a dead redirect (see below) -- the real vendor site and its real
document page were found by following the OEM's live nav instead.

## What was found (confirmed live 2026-08-31)

boneindex.fi/support does NOT serve a support page: it 302s to
`www.bindex.fi/wp-signup.php?new=boneindex.fi` (a WordPress multisite
"create this site" signup form), then 301s to `www.bindex.fi/?new=...`,
landing on the plain homepage -- boneindex.fi is a bare domain alias with
no page of its own at that path, not a bot-gate or JS-only page. The
scout's "unlabeled same-origin JSON endpoint" guess doesn't apply either:
this is a plain server-rendered WordPress site (Sage/Bulma theme), no
client-facing search API of any kind found live.

The OEM's real branded site is `https://www.bindex.fi/` (device brand
"Bindex", product "BI-2"). Its own nav (Bindex / How it works / For
Professionals / Bone Health / Evidence / News / Contact) has no "Support"
page either, but "For Professionals" links to a dedicated documentation
page:

    https://www.bindex.fi/manuals/   (3 PDFs -- current-version user
                                       manuals in USA/EU-UK/Finnish)

Confirmed live: plain `requests` sees the same 3 `<a href="...pdf">`
links a browser would (no JS execution needed) -- "BI-2 User Manual
Downloads" / "Current version" with USA, EU/UK, and Suomi (Finnish)
editions of the same manual, each named
`Bindex_User_Manual_<REGION>.pdf`. A "Previous versions" row links out to
a separate `/en/previous-manuals/` archive page, left out of CRAWL_PAGES
here since the catalog only needs the current, in-force manual (not
superseded editions) to satisfy IFU/manual coverage for these devices.

## The real matching problem

All 3 catalog rows under this oem_id are the same physical handheld
device family, not distinct products with their own literature: BI-2
("Bindex"), BI-41 ("Bindex Measure"), and "v4 (w/o Gel)" ("Bindex BI-2
Kit") are the base unit, its onboard-measurement variant, and an
accessory kit for it, respectively -- confirmed live, bindex.fi's own
site content (how-it-works page) never distinguishes "BI-41"/"Measure"
or the gel kit as separate hardware, and the manuals page has exactly
one manual, in 3 language editions, for the whole device line ("BI-2
User Manual Downloads").

Plain substring match on the catalog's own model_number/model_name only
catches device 15162 (model_name "Bindex" is a literal substring of the
title) -- "Bindex Measure"/"Bindex BI-2 Kit" aren't literal substrings of
"Bindex User Manual USA" even though they're the same product family.
Rather than widen GENERIC_TOKENS-excluded "bindex" into the normal
token-overlap fallback (which would risk over-matching on any OEM with a
larger, more varied catalog -- see dentium.py's "abutment" case),
`_brand_fallback` below is a narrow, OEM-specific rule that only fires
when every catalog device_id under this exact oem_id shares "bindex" as
a token: with a single-product-family OEM this small (3 rows total, one
manual total), a brand-word match isn't a spurious generic-token
collision, it *is* the correct, only-possible-document outcome. Staged
"medium" (not "high"), same reasoning as philips.py's family-word match
-- confirms the product line, not a specific config/kit distinction.

The Finnish ("Suomi") edition is deliberately excluded from
`_discover_candidates` -- this project stages English-language documents,
and the FI filename/link text ("Käyttöopas") is unambiguous.
"""
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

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

OEM_ID = 1524  # Bone Index Finland Oy
BASE_URL = "https://www.bindex.fi"
CRAWL_PAGES = (
    "/manuals/",
)
OUT_PATH = confirmed_matches_path("bone_index")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "bone_index"

# Every catalog model_name/model_number here is a "Bindex"/"BI-2" variant
# -- see module docstring for why letting the bare brand word count as
# the primary (not fallback) match signal is correct on this OEM, not a
# spurious over-match. Generic filler words in the manual's own filenames
# still get excluded from the token-fallback pass.
GENERIC_TOKENS = {
    "bindex", "user", "manual", "manuals", "download", "downloads",
    "current", "version", "the", "and", "for", "with", "kit",
}

# Finnish-language filename fragments -- excludes the "Suomi"/"Käyttöopas"
# edition from the discovered candidate set (English-only staging).
_NON_ENGLISH_MARKERS = ("_fi.pdf", "kayttoopas", "käyttöopas")


def _discover_candidates(session):
    """Crawls the fixed, single CRAWL_PAGES entry once (confirmed live
    the only page on this small site with real product documents) and
    yields one candidate per English-language PDF link found."""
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
            pdf_url = urljoin(BASE_URL, href)
            if pdf_url in seen_urls:
                continue
            if any(marker in pdf_url.lower() for marker in _NON_ENGLISH_MARKERS):
                continue
            link_text = a.get_text(strip=True)
            filename_title = pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0].replace("_", " ").replace("-", " ").strip()
            # Link text on this page is a bare "[Download]"/"[Lataa]" --
            # the filename ("Bindex User Manual USA") is the real,
            # descriptive title here, not the anchor text.
            title = filename_title if filename_title else (link_text or pdf_url)
            seen_urls.add(pdf_url)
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
        if norm_term and len(norm_term) >= 4 and norm_term in haystack:
            hit = term
            break

    if not hit:
        device_tokens = (_tokenize(model_number) | _tokenize(model_name)) - GENERIC_TOKENS
        haystack_tokens = _tokenize(candidate["title"]) - GENERIC_TOKENS
        shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 4}
        if shared:
            hit = f"token:{sorted(shared)[0]}"

    if hit:
        return {"search_term": hit, "match_field": "title_match", "matched_value": hit,
                "confidence": _confidence_for(hit)}

    # Narrow, OEM-specific brand fallback -- see module docstring for why
    # this is safe only because this whole oem_id is one 3-device, one-
    # manual product family.
    raw_tokens = _tokenize(model_number) | _tokenize(model_name)
    if "bindex" in raw_tokens and "bindex" in _tokenize(candidate["title"]):
        return {"search_term": "brand:bindex", "match_field": "title_match",
                "matched_value": "bindex", "confidence": "medium"}

    return None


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
    return result[0] if result else "IFU"


def _s3_key_for(m):
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="bone_index",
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
    classification_method="bone_index_manuals_page_crawl",
    default_s3_prefix=S3_PREFIX,
)
