"""
Winter Innovations Inc. (oem_id 4813) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-08-31 starting
from the user-supplied evidence URL, winter-innovations.com/resources
(redirects to www.winter-innovations.com/resources) -- a Wix site with no
client-facing search index, but the initial server-rendered HTML already
contains every PDF link and a real, human-authored filename-as-title in
each PDF thumbnail's Wix image metadata (`data-image-info` JSON on the
`<wow-image>` inside each link's `<a>`), so no JS execution/browser was
needed to discover either the links or their titles.

## What was found (confirmed live 2026-08-31)

One page, https://www.winter-innovations.com/resources, carries exactly
17 PDF links, all hosted on the same origin under
`/_files/ugd/2a9746_<hash>.pdf`. The `<a>` tags themselves have no link
text (empty strings) -- the real per-document title has to be read out of
the nearby `<wow-image data-image-info='{"imageData":{"name": "..."}}'>`
JSON blob, which carries the vendor's own filename for each document
image, e.g. "MKT501-3_B EasyWhip Technique Guides.jpg",
"MKT01A EasyWhip Product Sheet.jpg", "SF06 EasyWhip K210675.jpg" (that
last one names a real FDA 510(k) number, K210675).

## The real matching problem

This OEM has 2 devices in the catalog: SS-100/StitchStand and
EW-01-1/EasyWhip. Of the 17 PDFs on this page, every single one is
EasyWhip- or EasyGuide-branded (technique guides, product sheet, 510(k)
clearance letter, biomechanical comparison studies, case reports) --
confirmed live, NOT ONE of the 17 PDF titles contains "StitchStand" or
"SS-100", even though "StitchStand" does appear elsewhere in the page's
surrounding marketing copy (11 occurrences, confirmed via grep) -- it's
just not the subject of any document here. So this profile only ever
matches the EasyWhip device; StitchStand legitimately gets zero matches
from this OEM's one real document page, which is the honest outcome
rather than a gap in the matching logic.

`_match_candidate` requires a plain case-insensitive substring match of
the device's own model_name ("EasyWhip") against the candidate title --
no token-overlap fallback needed here since the model_name itself is a
distinctive, non-generic brand word that appears verbatim in the titles
that do belong to this device.
"""
import json
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import confidence_for as _confidence_for
from images_documents.matching_helpers import normalize as _normalize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 4813  # Winter Innovations Inc.
BASE_URL = "https://www.winter-innovations.com"
CRAWL_PAGES = ("/resources",)
OUT_PATH = confirmed_matches_path("winter_innovations")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "winter_innovations"


def _title_from_image(anchor):
    """Pulls the real document title out of the Wix image thumbnail's
    `data-image-info` JSON (the `<a>` tag itself carries no link text on
    this site) -- falls back to the PDF's own URL filename if that JSON
    is ever missing/unparseable on a future page revision."""
    img = anchor.find("wow-image")
    if img and img.get("data-image-info"):
        try:
            info = json.loads(img["data-image-info"])
            name = info.get("imageData", {}).get("name")
            if name:
                return name.rsplit(".", 1)[0] if "." in name else name
        except (ValueError, TypeError):
            pass
    return None


def _discover_candidates(session):
    """Crawls the single confirmed CRAWL_PAGES entry once and yields one
    candidate per PDF link found, with its title read from the nearby
    Wix image metadata (see `_title_from_image`)."""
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
            title = _title_from_image(a) or \
                pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0].replace("_", " ").replace("-", " ").strip()
            yield {"title": title, "url": pdf_url, "found_on_url": page_url}


def _match_candidate(device, candidate):
    """Plain, case-insensitive substring match of the device's own
    model_name against the candidate title -- see module docstring for
    why no token-overlap fallback is needed (or wanted) on this small,
    cleanly single-brand document set."""
    model_name = (device["model_name"] or "").strip()
    if not model_name or len(model_name) < 4:
        return None

    norm_name = _normalize(model_name)
    haystack = _normalize(candidate["title"])
    if norm_name and norm_name in haystack:
        return {"search_term": model_name, "match_field": "title_match",
                 "matched_value": model_name, "confidence": _confidence_for(model_name)}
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
    name="winter_innovations",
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
    classification_method="winter_innovations_resources_crawl",
    default_s3_prefix=S3_PREFIX,
)
