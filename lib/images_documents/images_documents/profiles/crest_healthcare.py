"""
Crest Healthcare Supply (oem_id 8949) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-08-31 starting
from the user-supplied https://cresthealthcare.com/resources page.

## What was found (confirmed live 2026-08-31)

cresthealthcare.com is a server-rendered ecommerce ("webstore" chunk)
site -- plain `requests` sees every link with no JS execution needed, and
there is no unlabeled JSON search endpoint anywhere in the page (the
scout's api_platform guess was wrong: no XHR/fetch call, no wp-json, no
GraphQL -- just static HTML with real `<a href="...pdf">` links). The
main /resources landing page itself only carries 2 generic PDFs, but it
links out to 5 more specific resource hub pages that between them carry
the real document set, all of which are in CRAWL_PAGES below:

    /resources                    (2 generic PDFs)
    /additionalresources          (adapter/order-form PDFs)
    /call-cord-resources          (call-cord technical-document PDFs)
    /pillow-speaker-resources     (pillow-speaker instruction/technical PDFs)
    /station-resources            (~150 nurse-call-station instruction PDFs)
    /cleaninginstructions         (cleaning-instruction PDFs, mostly other
                                    brands Crest resells -- not useful here)
    /certifications                (1 ISO cert PDF)

Confirmed live: crawling these 7 pages once yields 190 unique PDFs (347
raw `<a>` tags before de-duplicating the encoded/unencoded href variant
each page renders twice).

## The real matching problem (confirmed live) -- two distinct document
## naming schemes need two distinct match strategies

Crest's catalog here (oem_id 8949) is nurse-call-system hardware -- patient
stations, pillow speakers, call cords, corridor lights, roomstats -- and
the site names its PDFs two different ways depending on product type:

1. **Station PDFs are named by the catalog's own model_number, verbatim**
   (confirmed live: "/station-resources" -> ".../6121c instructions.pdf",
   ".../106406 instructions.pdf", ...; the catalog has device rows with
   model_number "6121C", "106406", ...). A plain normalized-substring
   match of model_number against the candidate title is a real,
   high-confidence identifier match here -- same reasoning as
   dentium.py's/philips.py's model_number-substring case. Confirmed live:
   114/673 devices match this way.

2. **Pillow-speaker/call-cord/roomstat PDFs are named by product FAMILY,
   not by the catalog's cryptic per-variant model_number** (e.g.
   model_number "XN15CCEIXXXXTAAYL"/model_name "Elite Digital" has no
   verbatim identifier anywhere in the document set, but the family word
   "Elite" is a whole word in "TD0001R5_Elite Digital Pillow Speakers for
   Responder 5.pdf"). `_family_word()` extracts the model_name's leading
   non-generic word (same technique as philips.py's `_family_word`, see
   that module for the general reasoning) and matches it as a whole
   *token* against the candidate title's tokens -- not a raw substring,
   confirmed live necessary: a raw-substring check wrongly matched
   model_name "MAIN JUNCTION AND AMPLIFIER UNIT,STAFFCALLPRO" (family
   word "MAIN") against "novaerus_portables_maintenance_sheet.pdf" purely
   because "main" is a substring of "maintenance", nothing to do with a
   junction/amplifier unit. Confirmed live, token-bounded: 175 further
   devices (Elite/SoftCall/DuraCall/CleanCall/Jeron/Roomstat families) get
   a real, correctly-family-matched document this way, with no more
   substring-inside-another-word false positives.

   Family-word matches are staged "medium" (same reasoning as
   philips.py's family-word case): the family word alone identifies the
   right product line and its real instruction/technical-document PDF,
   but not which exact per-variant model_number within that family the
   PDF's photos/diagrams depict -- a human reviewing
   `device_asset_staging` can tell "verified by model_number" apart from
   "right family, unverified variant" at a glance. Model_number-substring
   matches stay "high" (a real, specific identifier match, same as
   dentium.py's default).
"""
import re
import urllib.parse
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 8949  # Crest Healthcare Supply
BASE_URL = "https://cresthealthcare.com"
CRAWL_PAGES = (
    "/resources",
    "/additionalresources",
    "/call-cord-resources",
    "/pillow-speaker-resources",
    "/station-resources",
    "/cleaninginstructions",
    "/certifications",
)
OUT_PATH = confirmed_matches_path("crest_healthcare")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "crest_healthcare"

# Words too generic (boilerplate English, Crest's own name, or shared
# product-line boilerplate like "station"/"call"/"cord"/"pillow"/"spkr")
# to count as a distinguishing family word or shared token on their own
# -- same role as dentium.py's/philips.py's GENERIC_TOKENS. "main" is
# included deliberately: confirmed live it wrongly substring-matched
# "maintenance" -- see module docstring point 2 -- so token-bounded
# matching plus keeping it out of the family-word candidate pool both
# guard against that.
GENERIC_TOKENS = {
    "crest", "healthcare", "instructions", "instruction", "guide", "guides",
    "resources", "resource", "general", "system", "systems", "pillow",
    "spkr", "speaker", "speakers", "station", "stations", "call", "cord",
    "cords", "the", "and", "for", "with", "kit", "replacement", "assembly",
    "operating", "programming", "series", "specifications", "installation",
    "digital", "infrared", "corridor", "light", "dual", "single", "sgl",
    "wp", "waterproof", "not", "plate", "code", "blue", "white", "wht",
    "custom", "short", "long", "plug", "connection", "two", "way", "comm",
    "staff", "pro", "help", "emergency", "bath", "push", "button", "jack",
    "main",
}


def _discover_candidates(session):
    """Crawls the fixed CRAWL_PAGES list once (confirmed live: these 7
    pages, reached from the /resources hub, carry the whole real document
    set -- no site-wide crawl needed) and yields one candidate per PDF
    link found, deduped by decoded absolute URL."""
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
            # Some hrefs on this site contain raw spaces (e.g.
            # "/admin/documents/product attachments/.../X Instructions.pdf")
            # -- quote before urljoin/dedup so the encoded and unencoded
            # variants of the same link collapse to one candidate.
            quoted_href = urllib.parse.quote(urllib.parse.unquote(href), safe="/:%")
            pdf_url = urljoin(BASE_URL, quoted_href)
            if pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            link_text = a.get_text(strip=True)
            if link_text and link_text.lower() not in ("download", "click here", ""):
                title = link_text
            else:
                fname = urllib.parse.unquote(pdf_url.rsplit("/", 1)[-1])
                title = fname.rsplit(".pdf", 1)[0].replace("_", " ").replace("-", " ").strip()
            yield {"title": title, "url": pdf_url, "found_on_url": page_url}


def _family_word(model_name):
    """Extracts the leading, non-generic brand/family word from a
    marketing model name, e.g. "PILLOW SPKR,ELITE DIGITAL, ETKACOM" ->
    "ELITE". See module docstring point 2 for why this (and not the raw
    model_number) is the real match term for pillow-speaker/call-cord/
    roomstat devices."""
    for word in re.findall(r"[A-Za-z][A-Za-z0-9\-]*", model_name or ""):
        wl = word.lower().replace("-", "")
        if len(wl) >= 4 and wl not in GENERIC_TOKENS:
            return word
    return None


def _tokenize(s):
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    haystack_norm = _normalize(candidate["title"])

    # 1. model_number verbatim substring -- a real, specific identifier
    # match (confirmed live on station devices -- see module docstring
    # point 1), "high" confidence.
    if model_number and model_number.strip():
        norm_mn = _normalize(model_number)
        if len(norm_mn) >= 4 and norm_mn in haystack_norm:
            return {
                "search_term": model_number, "match_field": "model_number_match",
                "matched_value": model_number, "confidence": "high",
            }

    # 2. family-word token match -- the right product line, not a
    # verified exact variant (confirmed live -- see module docstring
    # point 2), "medium" confidence. Token-bounded (not substring) to
    # avoid matching a family word that's merely a substring of an
    # unrelated title word (e.g. "main" inside "maintenance").
    fam = _family_word(model_name)
    if fam:
        norm_fam = _normalize(fam)
        if len(norm_fam) >= 4 and norm_fam in _tokenize(candidate["title"]):
            return {
                "search_term": fam, "match_field": "family_word_match",
                "matched_value": fam, "confidence": "medium",
            }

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
    return urllib.parse.unquote(m["url"].rsplit("/", 1)[-1])


PROFILE = OemCrawlProfile(
    name="crest_healthcare",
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
    classification_method="crest_healthcare_resources_crawl",
    default_s3_prefix=S3_PREFIX,
)
