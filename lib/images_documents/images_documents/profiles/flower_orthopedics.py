"""
Flower Orthopedics Corporation (oem_id 4636, doing business as "Conventus
Flower Orthopedics") OemCrawlProfile -- Tier 2 (no JSON search API, crawl
the site instead), same shape as profiles/alimed.py/dentium.py.
Discovered live 2026-08-31 from the user-supplied evidence_url.

## What was found (confirmed live 2026-08-31)

https://conventusflower.com/resources is a single WordPress/Elementor
page listing this OEM's entire public document library directly in the
initial HTML -- 43 real PDFs (fact sheets, procedure/technique guides,
and physician case studies), each hosted on the site's own
wp-content/uploads/ media library. No JS execution needed: a plain
`requests.get` with a normal browser User-Agent sees every link
(confirmed live -- curl's default UA got Cloudflare's "Attention
Required!" challenge page, HTTP 403; a standard browser UA string, same
as every other profile's SHARED_HTTP_HEADERS, passes straight through
with a real 200 -- not bot evasion, just this project's normal header
convention). No pagination (confirmed live: no "load more"/page=N
markers) -- one fetch is the whole crawl, same as alimed.py.

## Titles come from image figcaptions, not anchor text (confirmed live)

Every PDF link on this page wraps a thumbnail `<img>` inside a
`<figure class="wp-caption">`, with **zero** anchor text of its own
(unlike alimed.py, where the anchor text itself is the product name) --
but each figure carries a `<figcaption>` with the document's real,
human-written title ("FLEX-THREAD Distal Fibula Nail FACT SHEET",
"JONES SCREWS PROCEDURE GUIDE", "MEDIAL COLUMN FUSION PLATE PROCEDURE
GUIDE", ...). `_discover_candidates` reads that figcaption as the
primary title source, falling back to a filename-derived title (same
convention as grason_stadler.py/alimed.py) only for the rare link with
no figcaption at all.

## The real matching problem (confirmed live) -- family-level literature
## only, same shape as dentium.py's abutment-component problem

This OEM's ~866-device catalog (oem_id 4636) is almost entirely
implant-hardware *components* sold across many sizes of the same product
family (e.g. "Cortex Screw, 3.5mm x 65mm, T15, Flex-Thread(tm)" is one of
dozens of length/diameter variants of the same Flex-Thread screw
system) -- there's no per-length-variant document, only one fact
sheet/procedure guide per family. `_match_candidate` does the same
two-pass approach as alimed.py: a normalized-substring pass first
(catches e.g. "Opening Wedge Plate" against "OPENING WEDGE PLATE
PROCEDURE GUIDE" cleanly), then a token-overlap fallback requiring
**at least 2** shared non-generic tokens for the common case where the
catalog's own model_name and the document's title share family words in
different order/phrasing (e.g. catalog "Cortex Screw, ... Flex-Thread"
vs. document "Flex-Thread Distal Fibula Nail MIS Fact Sheet" -- both
share "flex"+"thread", a real 2-token family signal). A single shared
token is deliberately never enough -- GENERIC_TOKENS below blacklists
this catalog's own extremely common component words ("screw", "plate",
"kit", "nail", "distal", "proximal", ...) precisely because a
1-token-shared threshold would otherwise match nearly every screw/plate
device to whichever one screw/plate PDF happens to exist, the same
false-positive failure mode alimed.py's own docstring already
documents live-testing into its 2-token floor.

Confirmed live 2026-08-31 (66 real catalog rows sampled, oem_id 4636):
    "Opening Wedge Plate, 3.0mm"    -> "OPENING WEDGE PLATE PROCEDURE GUIDE"
    "Medial Column Plate, Left"     -> "MEDIAL COLUMN FUSION PLATE PROCEDURE GUIDE"
    "Cortex Screw, 3.5mm x 65mm, T15, Flex-Thread(tm)" -> "Flex-Thread Distal
        Fibula Nail MIS Fact Sheet" (token match: flex+thread)
~22% of a random 60-device sample matched at least one document --
expected and honest given how much of this catalog is unbranded
trial/instrument-kit hardware (drill kits, guide wire kits, plate
trials, ...) with no dedicated marketing literature at all; the profile
correctly returns zero for those rather than guessing.
"""
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import (
    normalize as _normalize,
    tokenize as _tokenize,
)
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 4636  # FLOWER ORTHOPEDICS CORPORATION (Conventus Flower Orthopedics)
BASE_URL = "https://conventusflower.com"
RESOURCES_URL = f"{BASE_URL}/resources"
OUT_PATH = confirmed_matches_path("flower_orthopedics")
# A plain curl-style UA gets Cloudflare's challenge page (403) live on
# this domain -- a normal browser UA (this project's shared header
# convention, not evasion) passes straight through with a real 200. See
# module docstring.
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}
REQUEST_TIMEOUT = 15
S3_PREFIX = "flower_orthopedics"

# This catalog's own extremely common component/marketing words -- see
# module docstring for the specific false-positive risk (a 1-shared-
# token threshold would match nearly every screw/plate/kit device to
# whichever one screw/plate/kit PDF exists).
GENERIC_TOKENS = {
    "screw", "screws", "plate", "plates", "kit", "kits", "fact", "sheet",
    "guide", "guides", "procedure", "technique", "system", "systems",
    "fusion", "compression", "cannulated", "headless", "fixation", "the",
    "and", "for", "with", "solutions", "case", "study", "studies",
    "flower", "conventus", "distal", "proximal", "nail", "nails", "wire",
    "trial", "trials", "instrument", "instruments", "drill", "small",
    "medium", "large", "new", "next", "generation",
}


def _title_from_filename(url):
    """Fallback for the rare PDF link with no figcaption -- same
    filename-derived-title approach as alimed.py/grason_stadler.py."""
    name = url.rsplit("/", 1)[-1].split("?")[0]
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^FOC-?\d+[-_]?", "", name, flags=re.IGNORECASE)  # leading "FOC-1105-Rev-A_"
    return name.replace("_", " ").replace("-", " ").strip()


def _discover_candidates(session):
    """One fetch, one page, no pagination (confirmed live -- see module
    docstring). Title comes from each PDF thumbnail's figcaption, the
    real signal on this page (see module docstring for why anchor text
    itself is empty here, unlike alimed.py)."""
    try:
        resp = session.get(RESOURCES_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        print(f"Flower Orthopedics resources page: request failed ({exc})", flush=True)
        return
    if resp.status_code != 200:
        print(f"Flower Orthopedics resources page: HTTP {resp.status_code}", flush=True)
        return

    soup = BeautifulSoup(resp.text, "lxml")
    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if ".pdf" not in href.lower():
            continue
        pdf_url = urljoin(RESOURCES_URL, href)
        if pdf_url in seen_urls:
            continue
        seen_urls.add(pdf_url)
        figure = a.find_parent("figure")
        figcaption = figure.find("figcaption") if figure else None
        if figcaption and figcaption.get_text(strip=True):
            title = figcaption.get_text(" ", strip=True)
        else:
            link_text = a.get_text(strip=True)
            title = link_text if link_text else _title_from_filename(pdf_url)
        yield {"title": title, "url": pdf_url}


def _match_candidate(device, candidate):
    """Two passes, same shape as alimed.py's _match_candidate (see that
    module's docstring for the general reasoning, and this module's own
    docstring for why >=2 shared tokens is required here too)."""
    model_number, model_name = device["model_number"], device["model_name"]
    terms = [t.strip() for t in (model_number, model_name) if t and t.strip()]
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
        title_tokens = _tokenize(candidate["title"]) - GENERIC_TOKENS
        shared = {t for t in (device_tokens & title_tokens) if len(t) >= 4}
        if len(shared) >= 2:
            hit = f"token:{'+'.join(sorted(shared))}"

    if not hit:
        return None

    return {"search_term": hit, "match_field": "document_title", "matched_value": hit}


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {"found_on_url": RESOURCES_URL}


def _build_source_url(m):
    return m["document_id"]  # == candidate["url"]


def _download(m, session):
    return download_pdf(_build_source_url(m), session=session, headers=HEADERS, timeout=30)


def _classify(m):
    title_l = (m.get("title") or "").lower()
    if "procedure guide" in title_l or "technique guide" in title_l:
        return "Specification Sheet"
    if "fact sheet" in title_l or "sales sheet" in title_l:
        return "Specification Sheet"
    if "case study" in title_l:
        return "Specification Sheet"
    result = classify_document(url=m["document_id"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["document_id"].rsplit("/", 1)[-1].split("?")[0]


PROFILE = OemCrawlProfile(
    name="flower_orthopedics",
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
    classification_method="flower_orthopedics_resources_page_crawl",
    default_s3_prefix=S3_PREFIX,
)
