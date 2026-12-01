"""
United Orthopedic Corp. (oem_id 2278) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-08-31 starting
from the user-supplied https://unitedorthopedic.com/support page (which
301-redirects to /medical-professional-download -- the scout's guess URL
was a dead alias for this real page, not a distinct endpoint).

## What was found (confirmed live 2026-08-31)

/medical-professional-download is a single, large, server-rendered page
(no JS execution needed -- plain `requests` sees every link) that lists
United Orthopedic's whole public document library directly in its
initial HTML: 67 unique PDFs (Brochures, Surgical Technique Guides, and
regulatory "SSCP" summaries) spanning `asset.mizuho.com`-style paths
under both unitedorthopedic.com/Developer/... and .../wp-content/
uploads/... -- confirmed live, no unlabeled JSON search API anywhere on
the page (no XHR/fetch, no wp-json product-search endpoint) despite the
scout's api_platform guess; this is a plain document library, Tier 2.

## The real matching problem (confirmed live) -- product-family word/
## token overlap, same shape as crest_healthcare.py's pillow-speaker case

This OEM's catalog (oem_id 2278) is orthopedic implant hardware -- hip
stems, knee systems, acetabular cups, cages, screws -- named by real
product-family model_names ("Resolve Modular Stem", "U-Motion II",
"UCP Stem", "USTAR II Knee System", ...) that map directly onto this
site's own document titles ("Resolve-Modular-Stem-Surgical-Technique-
Guide.pdf", "U-Motion-II-PLUS-Stem-Surgical-Technique-Guide.pdf", ...).
No per-device model_number identifier appears in any document title
here (confirmed live) -- these are catalog part numbers
("9107-5120-RC"), not anything the vendor's own PDF filenames use -- so
unlike crest_healthcare.py/dentium.py this profile has no model_number-
substring "high" tier at all; every match here is a model_name token
match against the title, confirmed live and tuned against this specific
document set for two false-positive patterns:

1. **Company-name/boilerplate tokens** ("united", "hip", "knee", "stem",
   "system", "brochure", "guide", "surgical", "technique", "modular",
   "revision", "instructions", "card", "profile", ...) are in
   GENERIC_TOKENS -- without them, "United Hip System" wrongly token-
   matched via "united" alone to an unrelated "United Implant Card
   Instructions for HCP" PDF, and "Resolve Modular Revision Stem" matched
   any of a dozen other "Modular"/"Stem"-titled brochures rather than
   specifically the Resolve one.

2. **Generic orthopedic-hardware descriptors** ("locking", "cancellous",
   "screw", "cortical", "plate", "fixation") are ALSO in GENERIC_TOKENS,
   confirmed live necessary: without them, every "Cancellous locking
   screw, ..." device (a generic bone screw, 13 size variants in this
   catalog) wrongly token-matched to "Locking-Cage-Surgical-Technique-
   Guide.pdf" purely because both mention "locking" -- a screw is not a
   cage; "locking" alone said nothing real about which document.

Confirmed live: 173/389 devices get a real, family-correct document this
way. Confidence: "high" when 2+ non-generic tokens are shared (e.g.
"Locking Cage" -> {locking, cage} against "Locking-Cage-Brochure" -- wait,
"locking" is itself generic, so this case in practice fires on pairs like
{xpe, full} or {locking-cage's own model_name word "cage"} -- see
_match_candidate) or when the single shared token is long/specific enough
(>=6 normalized chars, e.g. "resolve", "conformity", "replicase") to not
plausibly be a coincidence; "medium" for a single shorter or catalog-
specific-acronym token (e.g. "ucp", "utf", "uts", "ustar", "psa" -- real,
but short enough that a human should confirm the exact document version).
"""
import re
import urllib.parse
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 2278  # UNITED ORTHOPEDIC CORP.
BASE_URL = "https://www.unitedorthopedic.com"
CRAWL_PAGES = (
    "/medical-professional-download",
)
OUT_PATH = confirmed_matches_path("united_orthopedic")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 20
S3_PREFIX = "united_orthopedic"

# See module docstring points 1 and 2 for the two confirmed-live false-
# positive patterns these guard against -- company/boilerplate words and
# generic orthopedic-hardware descriptors alike.
GENERIC_TOKENS = {
    "stem", "cup", "system", "knee", "hip", "brochure", "guide", "surgical",
    "technique", "total", "implant", "the", "and", "for", "with", "case",
    "revision", "modular", "international", "un", "developer", "downloads",
    "sscp", "archived", "document", "um", "user", "manual",
    "v2", "v3", "v4", "v5", "v6", "united", "hcp", "card", "instructions",
    "company", "profile", "replacement", "locking", "cancellous", "screw",
    "cortical", "plate", "fixation",
}

# Confirmed live: this site's own <a> link text for nearly every PDF is
# just the generic document-type label, never the product name -- see
# _discover_candidates for why the filename is used instead whenever the
# link text normalizes to one of these.
GENERIC_LINK_TEXTS = {
    _normalize(s) for s in (
        "brochure", "surgical technique guide", "daa surgical technique guide",
        "user manual", "download", "click here", "",
    )
}


def _discover_candidates(session):
    """Crawls the fixed CRAWL_PAGES list once (confirmed live: this one
    page carries the whole real document set -- no site-wide crawl or
    pagination needed, the "load-more"/pagination markup on the page is
    unrelated boilerplate JS, everything is already in the initial HTML)
    and yields one candidate per PDF link found, deduped by URL."""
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
            seen_urls.add(pdf_url)
            # Confirmed live: this page's link text is almost always just
            # the generic doc-type label ("Brochure", "Surgical Technique
            # Guide", "DAA Surgical Technique Guide", ...), never the
            # product family name -- the real distinguishing name only
            # lives in the filename (e.g. "Resolve-Modular-Stem-Brochure
            # .pdf"). So the filename-derived title is preferred whenever
            # the link text is one of these generic labels, not just
            # "download"/empty.
            link_text = a.get_text(strip=True)
            fname = urllib.parse.unquote(pdf_url.rsplit("/", 1)[-1])
            filename_title = fname.rsplit(".pdf", 1)[0].replace("_", " ").replace("-", " ").strip()
            if link_text and _normalize(link_text) not in GENERIC_LINK_TEXTS:
                title = link_text
            else:
                title = filename_title
            yield {"title": title, "url": pdf_url, "found_on_url": page_url}


def _match_candidate(device, candidate):
    """Token-overlap match between model_name and candidate title -- see
    module docstring for why there's no model_number tier here and how
    GENERIC_TOKENS was tuned against this OEM's two confirmed-live
    false-positive patterns."""
    model_name = device["model_name"]
    if not model_name or model_name.strip() in ("NA", "--", ""):
        return None

    device_tokens = {t for t in (_tokenize(model_name) - GENERIC_TOKENS) if len(t) >= 3}
    if not device_tokens:
        return None

    title_tokens = _tokenize(candidate["title"]) - GENERIC_TOKENS
    shared = device_tokens & title_tokens
    if not shared:
        return None

    confidence = "high" if len(shared) >= 2 or any(len(t) >= 6 for t in shared) else "medium"
    term = sorted(shared)[0]
    return {
        "search_term": f"token:{term}", "match_field": "family_token_match",
        "matched_value": ",".join(sorted(shared)), "confidence": confidence,
    }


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
    return urllib.parse.unquote(m["url"].rsplit("/", 1)[-1])


PROFILE = OemCrawlProfile(
    name="united_orthopedic",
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
    classification_method="united_orthopedic_medical_professional_download_crawl",
    default_s3_prefix=S3_PREFIX,
)
