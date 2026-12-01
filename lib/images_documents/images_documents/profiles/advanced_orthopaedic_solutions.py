"""
Advanced Orthopaedic Solutions (AOS) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-09-01 from the
full OEM tier scout's "TIER 2 CANDIDATE" bucket (robots.txt-declared
sitemap, no JSON-API signal) -- by far the largest device count of any
Tier 2/Tier 1 candidate reviewed this pass (2,580 devices on file,
oem_id 6832).

## What was found (confirmed live)

aosortho.com is a small Squarespace site (71 URLs total in its sitemap.xml
-- confirmed live, no deeper crawl needed) with a single dedicated IFU hub
page, /ifu, linking every product family's Instructions for Use PDF
directly -- 14 PDF links total, hosted on Squarespace's own asset CDN
(aosortho.com/s/<filename>.pdf), no auth, no bot-gate observed. Two of the
14 are opaque numeric-filename PDFs (300652_W.pdf, 300636_J.pdf) with no
recoverable product name and one ("Previous-Revisions-...") is a
changelog, not a device document -- all three are skipped (see
SKIP_FILENAME_PATTERNS).

## The matching problem (confirmed live)

AOS's IFU PDFs are titled by **surgical system/product family**
("Galileo", "Da-Vinci", "Magellan", "Humeral-Nail", ...), one per family,
while catalog.device_details' 2,580 rows for this OEM are overwhelmingly
individual **instrument/component SKUs within those families**
("CAPTURING ROD, GALILEO® LAG SCREW", "PROXIMAL LATERAL TIBIA PLATE,
RIGHT, 14 HOLE", "SAXENA RETRACTOR", ...) -- confirmed live via a sample
query. Only a fraction of these device names actually carry a
family-identifying word; the rest are generic tool descriptions with no
brand name in them at all (plate hole-counts, generic driver/retractor
names) and are correctly left unmatched rather than guessed at, same
"positive evidence only" stance this project takes everywhere else.
Family names are multi-word ("External Fixation", "Cannulated Screw
System"), so this profile skips straight to the token-overlap pass (no
whole-substring pass, unlike grason_stadler.py) -- a multi-word family
name is very unlikely to appear as an exact substring in a short
instrument name even when it clearly belongs to that family.
"""
import re
from urllib.parse import urljoin

import requests

from images_documents.classification import classify_document
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 6832  # ADVANCED ORTHOPAEDIC SOLUTIONS, INC.
BASE_URL = "https://www.aosortho.com"
IFU_PAGE_URL = f"{BASE_URL}/ifu"
OUT_PATH = confirmed_matches_path("advanced_orthopaedic_solutions")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "advanced-orthopaedic-solutions"

# Not tied to one product family -- an opaque Squarespace asset filename
# with no recoverable product name (300652_W.pdf, 300636_J.pdf), or a
# changelog rather than a device document (Previous-Revisions). Confirmed
# live 2026-09-01: none of these carry a usable family word.
SKIP_FILENAME_PATTERNS = (
    re.compile(r"^\d+_[A-Za-z]\.pdf$", re.IGNORECASE),
    re.compile(r"previous.?revisions", re.IGNORECASE),
)

# Generic surgical/company vocabulary that appears across nearly every
# family's IFU filename and nearly every device name in this catalog --
# requiring a shared word from this set alone would match almost
# everything to almost everything. Kept deliberately narrow to real
# generic terms, not brand words (galileo/magellan/davinci/fibonacci/
# newton/clavicle/fibular/humeral/modular all stay eligible).
GENERIC_TOKENS = {
    "ifu", "revision", "aos", "system", "systems", "nail", "screw", "screws",
    "plate", "plates", "fixation", "external", "instructions", "instrument",
    "instruments", "single", "use", "sterile", "proof", "cannulated", "case",
}


def _title_from_filename(url):
    """Same filename-slug-to-title derivation as grason_stadler.py's
    _title_from_filename (AOS's Squarespace PDFs carry no reliable anchor
    text either -- confirmed live every /ifu link just says "Download
    IFU-XXXX PDF"), stripped of the leading "IFU-XXXX-" catalog number and
    trailing "_Revision-X_EN" suffix Squarespace/AOS append."""
    name = url.rsplit("/", 1)[-1]
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^IFU-\d+-", "", name, flags=re.IGNORECASE)
    name = re.sub(r"_Revision-[A-Za-z0-9]+(_EN)?$", "", name, flags=re.IGNORECASE)
    return name.replace("_", " ").replace("-", " ").strip().title()


def _discover_candidates(session):
    """Single-page crawl -- confirmed live the whole document set is one
    HTTP request (/ifu), no per-product-page walk needed unlike
    grason_stadler.py. Yields one candidate per real device PDF, skipping
    the family-less ones (see SKIP_FILENAME_PATTERNS)."""
    try:
        resp = session.get(IFU_PAGE_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        print(f"/ifu: request failed ({exc})", flush=True)
        return
    if resp.status_code != 200:
        print(f"/ifu: HTTP {resp.status_code}", flush=True)
        return

    from bs4 import BeautifulSoup
    soup = BeautifulSoup(resp.text, "lxml")

    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if ".pdf" not in href.lower():
            continue
        pdf_url = urljoin(BASE_URL, href)
        if pdf_url in seen_urls:
            continue
        seen_urls.add(pdf_url)
        filename = pdf_url.rsplit("/", 1)[-1]
        if any(pat.search(filename) for pat in SKIP_FILENAME_PATTERNS):
            continue
        title = _title_from_filename(pdf_url)
        yield {"title": title, "url": pdf_url}


def _match_candidate(device, candidate):
    """Token-overlap only (see module docstring for why a whole-substring
    pass is skipped for this vendor) -- requires a shared non-generic word
    of >=4 chars between the device's model_number/model_name and the
    candidate PDF's family title."""
    device_tokens = (_tokenize(device["model_number"]) | _tokenize(device["model_name"])) - GENERIC_TOKENS
    if not device_tokens:
        return None
    title_tokens = _tokenize(candidate["title"]) - GENERIC_TOKENS
    shared = {t for t in (device_tokens & title_tokens) if len(t) >= 4}
    if not shared:
        return None
    term = sorted(shared)[0]
    return {"search_term": f"token:{term}", "match_field": "family_token", "matched_value": term}


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {"found_on_url": IFU_PAGE_URL}


def _build_source_url(m):
    return m["document_id"]


def _download(m, session):
    """A public Squarespace CDN asset, confirmed live to resolve with no
    auth. Same magic-byte %PDF- defensive check as grason_stadler.py's
    download, for the same reason (direct third-party asset URL, not a
    guaranteed-PDF API endpoint)."""
    return download_pdf(_build_source_url(m), session=session, headers=HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["document_id"], title=m["title"])
    return result[0] if result else "IFU"


def _s3_key_for(m):
    return m["document_id"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="advanced_orthopaedic_solutions",
    oem_ids=[OEM_ID],
    out_path=OUT_PATH,
    discover_candidates=_discover_candidates,
    match_candidate=_match_candidate,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=100,
    max_matches_per_device=3,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="aos_ifu_page_crawl",
    default_s3_prefix=S3_PREFIX,
)
