"""
AliMed OemCrawlProfile -- Tier 2 (no JSON search API, crawl the site
instead). Same shape as profiles/grason_stadler.py, but simpler: AliMed
publishes one flat documentation page listing every public IFU/spec-sheet
PDF directly, rather than a set of category pages that each need
following into individual product pages.

Discovered live 2026-08-13 starting from a user-supplied URL
(alimed.com/pages/documentation, found via the oem_tier_scout.py scan's
homepage-only-signal path, which correctly flagged AliMed's Klevu widget
as "unconfirmed" -- Klevu was a red herring; the real document source
here needs no search API at all).

## What was found (confirmed live)

https://www.alimed.com/pages/documentation is a single, server-rendered
page (no JS execution needed -- plain `requests` sees the same 123 PDF
links a browser does) listing AliMed's public product documents. Each
document is one `<a href="...pdf">` inside an `<li>`, with real,
human-written anchor text naming the product ("Adjustable Heel Lift",
"Bed Pan", "Duo Laminate D-Sole", ...) -- unlike Grason-Stadler, where
most PDF links carried no anchor text and the filename was the only
signal, AliMed's anchor text alone is a strong match signal on its own.

Every PDF is hosted on alimed.widen.net (Widen, a third-party DAM/asset
platform) -- but NOT every href on the page is a direct file link.
Confirmed live 2026-08-13 (caught by Stage 2's own magic-byte check,
which is exactly what it's for): Widen serves two different URL shapes
for the same asset --
  `/view/pdf/{asset_id}/{filename}?t.download=true&u=...` -- an HTML
    *viewer* page (real 200, `text/html`, needs JS to actually trigger
    the download -- a plain `requests.get` never sees a PDF byte here)
  `/content/{asset_id}/pdf/{filename}` -- the real direct file
    (`application/pdf`, `%PDF-` magic bytes, no query string needed)
Most links on the documentation page use the `/view/pdf/` viewer shape,
so `_canonicalize_pdf_url()` rewrites every discovered URL into the
`/content/.../pdf/...` shape before it's ever used as `document_id`/
`source_url` -- both shapes point at the same asset_id, so this is a
pure URL-format fix, not a different-document risk.

No pagination on this page (confirmed live: no "Load More"/`page=2`
markers in the response) -- one fetch is the whole crawl.

## Why token-overlap fallback rarely fires here

AliMed's anchor text is usually a clean, short product name close to the
catalog's own model_name, so the primary normalized-substring match
(pass 1, same as Grason-Stadler) is expected to carry most of the real
hits. The token-overlap fallback (pass 2) still exists for the cases
where AliMed's product page uses a different phrasing than the catalog
row (e.g. catalog "ALIBLUE PRONE POSITIONING SET" vs document title
"AliBlue Gel Patient Positioner IFU" -- confirmed live neither string is
a substring of the other, but both share the non-generic tokens "aliblue"
and "positioning"/"positioner").
"""
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 8119  # ALIMED, INC.
DOC_PAGE_URL = "https://www.alimed.com/pages/documentation"
OUT_PATH = confirmed_matches_path("alimed")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "alimed"

# AliMed's own IFU filenames carry a shared "IFU" token and revision
# codes ("REV0925", "R03") that would otherwise pollute a filename-based
# match -- not an issue here since anchor text (not filename) is the
# primary match signal, but still stripped from the fallback haystack so
# a stray "web"/"pdf" doesn't count as a shared token.
#
# Live-tested 2026-08-13 against the first 50 AliMed devices with a
# single-shared-token threshold: 158/159 "matches" came from this
# fallback, and inspection showed most were noise -- "POWER LEG HAND
# TABLE..." matched an unrelated "VeriClean O.R. Table Strap" purely on
# the word "table"; "TRANSFER AID COVER MD" matched "Cart Cover Sell
# Sheet" purely on "cover". A handful of generic product-line words
# (table, strap, positioner, positioning, cover, hand, freedom, ...) were
# each shared by 5-11 unrelated devices/documents. Fixed two ways: this
# list grew substantially to blacklist those magnet words, AND
# _match_candidate now requires >=2 shared non-generic tokens (a single
# shared word is never enough evidence on its own -- see there).
GENERIC_TOKENS = {
    "alimed", "ifu", "web", "pdf", "product", "sheet", "brochure", "sell",
    "instructions", "instruction", "use", "for", "with", "the", "and",
    "guide", "manual", "kit", "system", "positioner", "positioners",
    "positioning", "position", "table", "strap", "straps", "cover",
    "covers", "hand", "leg", "arm", "freedom", "spring", "gas", "power",
    "pad", "pads", "padded", "universal", "deluxe", "super", "bariatric",
    "closure", "piece", "roll", "set", "care", "medical", "patient",
    "therapy", "support", "orthosis", "splint", "clean", "vericlean",
}


_VIEW_PDF_RE = re.compile(r"^https://alimed\.widen\.net/view/pdf/([^/]+)/([^/?]+)")


def _canonicalize_pdf_url(url):
    """Rewrites Widen's `/view/pdf/{id}/{filename}` HTML-viewer URL shape
    into the `/content/{id}/pdf/{filename}` shape that actually serves
    the raw PDF bytes -- see module docstring for how this was caught
    (Stage 2's magic-byte check rejected every `/view/pdf/` URL live,
    2026-08-13). URLs already in the `/content/` shape pass through
    unchanged."""
    m = _VIEW_PDF_RE.match(url)
    if m:
        asset_id, filename = m.group(1), m.group(2)
        return f"https://alimed.widen.net/content/{asset_id}/pdf/{filename}"
    return url


def _title_from_filename(url):
    """Fallback for the rare PDF link with empty anchor text -- same
    filename-derived-title approach as grason_stadler.py, stripping the
    Widen-assigned leading numeric/rev code and trailing query string."""
    name = url.rsplit("/", 1)[-1].split("?")[0]
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^\d+REV\d+[-_]?", "", name)  # leading "8180REV0925_"
    name = re.sub(r"^\d+[-_]?", "", name)         # leading bare "6913_"
    return name.replace("_", " ").replace("-", " ").strip().title()


def _discover_candidates(session):
    """One fetch, one page, no pagination (confirmed live -- see module
    docstring). Every <a href="*.pdf"> is a candidate; anchor text is the
    primary title/match signal, filename is only a fallback for the rare
    link with no text."""
    try:
        resp = session.get(DOC_PAGE_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        print(f"AliMed documentation page: request failed ({exc})", flush=True)
        return
    if resp.status_code != 200:
        print(f"AliMed documentation page: HTTP {resp.status_code}", flush=True)
        return

    soup = BeautifulSoup(resp.text, "lxml")
    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if ".pdf" not in href.lower():
            continue
        pdf_url = _canonicalize_pdf_url(urljoin(DOC_PAGE_URL, href))
        if pdf_url in seen_urls:
            continue
        seen_urls.add(pdf_url)
        link_text = a.get_text(strip=True)
        title = link_text if link_text else _title_from_filename(pdf_url)
        yield {"title": title, "url": pdf_url}


def _match_candidate(device, candidate):
    """Two passes, same shape as grason_stadler._match_candidate:
      1. normalized-substring match (model_number or model_name against
         the document's title -- usually a clean product name here).
      2. token-overlap fallback for phrasing mismatches (see module
         docstring), requiring **at least 2** shared non-generic tokens.

    Live-tested 2026-08-13: a 1-shared-token threshold produced 158
    matches on the first 50 devices, nearly all noise (a single shared
    generic-ish word like "table" or "cover" is not the same claim as
    "this document is about this device" -- see GENERIC_TOKENS'
    docstring for the specific false positives found). Requiring 2 tokens
    is a real precision floor: two independently-generic words both
    showing up together is a much stronger coincidence than one."""
    model_number, model_name = device["model_number"], device["model_name"]
    terms = [t.strip() for t in (model_number, model_name) if t and t.strip()]
    if not terms:
        return None

    haystack = _normalize(candidate["title"])
    hit = None
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and norm_term in haystack:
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
    return {"found_on_url": DOC_PAGE_URL}


def _build_source_url(m):
    return m["document_id"]  # == candidate["url"], the direct Widen-hosted PDF


def _download(m, session):
    """Public, ungated Widen-hosted asset -- confirmed live these resolve
    directly with no auth. Same magic-byte %PDF- defensive check every
    other profile's direct-asset download uses."""
    return download_pdf(_build_source_url(m), session=session, headers=HEADERS, timeout=30)


def _classify(m):
    """Almost everything on this page is titled/filenamed "...IFU" --
    classify_document's own keyword table handles that; a "Sell Sheet"/
    "Product Sheet"/"Brochure" falls through to its Specification Sheet
    default, same convention as grason_stadler.py."""
    result = classify_document(url=m["document_id"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["document_id"].rsplit("/", 1)[-1].split("?")[0]  # filename, no query string


PROFILE = OemCrawlProfile(
    name="alimed",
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
    classification_method="alimed_documentation_page",
    default_s3_prefix=S3_PREFIX,
)
