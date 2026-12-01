"""
FORBES REHAB SERVICES INC (oem_id 9257, brand "Forbes AAC") OemCrawlProfile
-- Tier 2 (no JSON search API, crawl the site instead). Discovered live
2026-08-31 starting from the scout's evidence_url (forbesaac.com/support,
301s to www.forbesaac.com/support).

## What was found (confirmed live 2026-08-31)

forbesaac.com is a Wix site (Thunderbolt renderer) -- the scout's
"unlabeled same-origin JSON endpoint" guess doesn't hold up: no such
endpoint was found live, and none is needed. /support itself carries no
PDFs directly; it's a plain server-rendered nav hub (confirmed live, no
JS execution needed -- plain `requests` sees the same anchor list a
browser would) linking out to per-product-family resource pages,
including the two that matter for this OEM's 2-device catalog:

    https://www.forbesaac.com/proslate-resources                (6 PDFs)
    https://www.forbesaac.com/winslate-and-spark-support-articles (15 PDFs)

Both are real, on-target document pages: ProSlate resources page has
"Where to start with the ProSlate", "CoughDrop for ProSlate Quick Start
Guide", "Spanish version of the ProSlate Sales sheet"; WinSlate/Spark
page has "WinSlate for Kids Spanish Sales Sheet", "How to keep your
WinSlate running", "Set up phone with WinSlate", etc. -- title-matching
real PDFs for this OEM's own ProSlate/WinSlate catalog rows, not generic
marketing filler.

## Title extraction (Wix quirk)

Wix's own PDF `<a>` tags on these pages carry no anchor text (an image
thumbnail or an empty rich-text wrapper is the only visible content) --
confirmed live, `a.get_text()` is empty for nearly every PDF link here.
The real, human-written title is the nearest preceding `<h4>/<h5>/<h6>`
heading block in document order (Wix renders each resource as a
heading-then-thumbnail-link pair) -- `_nearest_heading_title` walks
backward from the link node to find it, falling back to the `<img>`
alt text inside the link itself (present on a few entries, e.g. "Guided
Access information sheet") when no heading exists above it. Filenames
are opaque Wix asset hashes (`_files/ugd/2b2e96_<hex>.pdf`), so unlike
dentium.py/bone_index.py there is no usable filename fallback here --
where both a heading and alt text come back empty (never observed live
on these two pages, but possible on this pattern) the candidate is
dropped rather than staged with no readable title.

## The real matching problem

Both catalog rows are one product family each (model_name "WinSlate",
"ProSlate" -- clean, non-generic brand words), and both resource pages
mix same-family support articles ("Calibrate Page for WinSlate work
sheet") with a few cross-family accessory documents (the WinSlate page
also covers "Spark", a separate remote-control accessory brand, not a
catalog row for this OEM). A plain normalized-substring match on the
catalog's own model_name ("winslate" / "proslate") is precise enough on
its own here -- both are specific enough brand words that no
token-overlap fallback is needed (unlike dentium.py's abutment case),
and it correctly excludes the pure-Spark documents that don't mention
either catalog product name at all.
"""
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import (
    candidate_terms as _candidate_terms,
    confidence_for as _confidence_for,
    normalize as _normalize,
)
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 9257  # FORBES REHAB SERVICES INC
BASE_URL = "https://www.forbesaac.com"
CRAWL_PAGES = (
    "/proslate-resources",
    "/winslate-and-spark-support-articles",
)
OUT_PATH = confirmed_matches_path("forbes_aac")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "forbes_aac"
_HEADING_TAGS = ("h4", "h5", "h6")


def _nearest_heading_title(a_tag):
    """See module docstring "Title extraction (Wix quirk)". Some of these
    PDF `<a>` tags do wrap real bolded title text directly (checked
    first) -- but most don't, and the real title is instead the nearest
    *preceding* heading block in document order. Confirmed live: that
    preceding `<h4>/<h5>/<h6>` sometimes also contains a longer
    descriptive paragraph *after* the bolded title (both inside the same
    heading tag, title first) -- so when falling back to a preceding
    heading, only its first non-empty child fragment is used, not the
    heading's full concatenated text, to avoid appending that trailing
    description onto the title. `<img alt>` inside the link itself is
    the last fallback for entries with no heading above them."""
    own_text = a_tag.get_text(strip=True)
    if own_text:
        return own_text
    node = a_tag.find_previous(_HEADING_TAGS)
    if node:
        first_string = next((s.strip() for s in node.stripped_strings if s.strip()), None)
        if first_string:
            return first_string
    img = a_tag.find("img")
    if img and img.get("alt"):
        return img["alt"].strip()
    return None


def _discover_candidates(session):
    """Crawls the fixed, small CRAWL_PAGES list once (confirmed live
    these are the only 2 pages on this OEM's site with real, on-target
    product documents for its 2-device catalog) and yields one candidate
    per PDF link found, deduped by URL (Wix repeats the same PDF href
    across a heading link and a thumbnail-image link)."""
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
            title = _nearest_heading_title(a)
            if not title:
                continue  # no readable title anywhere -- see module docstring
            seen_urls.add(pdf_url)
            yield {"title": title, "url": pdf_url, "found_on_url": page_url}


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    terms = _candidate_terms(model_number, model_name)
    if not terms:
        return None

    haystack = _normalize(candidate["title"])
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and len(norm_term) >= 4 and norm_term in haystack:
            return {"search_term": term, "match_field": "title_match", "matched_value": term,
                    "confidence": _confidence_for(term)}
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
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="forbes_aac",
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
    classification_method="forbes_aac_resource_pages_crawl",
    default_s3_prefix=S3_PREFIX,
)
