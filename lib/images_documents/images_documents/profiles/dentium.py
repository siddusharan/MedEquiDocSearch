"""
Dentium USA (oem_id 7609) OemCrawlProfile -- Tier 2 (no JSON search API,
crawl the site instead). Discovered live 2026-08-20 starting from
dentiumusa.com's homepage, which links to a fixed, small set of
"education-resources" pages -- a Webflow site (cdn.prod.website-files.com
asset host) with no client-facing search index at all, just plain,
server-rendered HTML pages that each list a handful of real PDF documents
directly in the initial response (confirmed live: no JS execution needed,
plain `requests` sees every link).

## What was found (confirmed live 2026-08-20)

Three pages carry real, on-target documents:

    https://www.dentiumusa.com/education-resources/ifu             (2 PDFs)
    https://www.dentiumusa.com/education-resources/catalog-manual  (22 PDFs)
    https://www.dentiumusa.com/education-resources/certificates    (1 PDF)

(A fourth page this same nav links to, /education-resources/literatures,
was checked live and carries zero PDF links in its HTML at all -- looks
like a video/news gallery mislabeled in the nav, not a document page --
so it's deliberately left out of CRAWL_PAGES rather than crawled for
nothing.)

Real-document check (2026-08-20): the catalog-manual page alone surfaces
"SuperLine II, SuperLine, and Implantium Product Catalog", "SuperLine &
Implantium Surgical/Prosthesis Manual", "SuperLine II Leaflet", and
"Angled Screw Abutment Flyer" -- title-matching real PDFs for this OEM's
own SuperLine II/SuperLine/Implantium/Screw-Abutment catalog rows, not
generic marketing filler. The ifu page adds a real
"PN2442-11 Implantium, SuperLine, SuperLine II eIFU" instructions-for-use
PDF covering the same three fixture systems.

## The real matching problem

Dentium's catalog here (oem_id 7609) is almost entirely abutment
*components* for one implant fixture system (Screw/Ball/Dual/Combi/
Healing/Temporary Abutment, Abutment Screw, ...) rather than named
products with their own literature. Only the fixture systems themselves
(SuperLine, SuperLine II, Implantium) and one component (Screw Abutment,
via "Angled Screw Abutment Flyer") have a real matching document in this
site's small document set -- confirmed live, the other abutment types
have no dedicated PDF anywhere in these 3 pages. `_match_candidate` below
does a plain title-substring pass first (catches SuperLine/SuperLine II/
Implantium and "Screw Abutment" against "...Screw Abutment Flyer" cleanly
since the word order lines up), then a token-overlap fallback for the
reversed-word-order case ("Abutment Screw" vs. "...Screw Abutment...").
"abutment" itself is deliberately in GENERIC_TOKENS -- it's in nearly
every one of this OEM's catalog model_names, so letting it count as a
shared token on its own would wrongly match every abutment device to the
one "Angled Screw Abutment Flyer" PDF; only a second, non-generic shared
word (e.g. "screw") earns a token-fallback match.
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

OEM_ID = 7609  # DENTIUM USA
BASE_URL = "https://www.dentiumusa.com"
CRAWL_PAGES = (
    "/education-resources/ifu",
    "/education-resources/catalog-manual",
    "/education-resources/certificates",
)
OUT_PATH = confirmed_matches_path("dentium")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "dentium"

# "abutment"/"dentium"/etc. are shared by nearly every catalog model_name
# on this OEM (almost the whole catalog is "<word> Abutment" component
# variants) -- see module docstring for why letting these count as a
# shared token alone would over-match every abutment device to whichever
# one abutment PDF happens to exist.
GENERIC_TOKENS = {
    "dentium", "abutment", "system", "systems", "implant", "implants",
    "the", "and", "for", "with", "product", "catalog", "flyer", "manual",
    # Plain English words that happen to appear in unrelated PDF titles on
    # this small, mixed document set (confirmed live: "short"/"long"
    # alone wrongly token-matched "Combi Short/Long Abutment" to a
    # totally unrelated "SuperLine II 7 mm Short Implant Flyer"/"Over 15
    # Years of Long-Term Data" marketing PDF) -- not a real distinguishing
    # signal on this OEM's document set.
    "short", "long",
}


def _discover_candidates(session):
    """Crawls the fixed, small CRAWL_PAGES list once (no site-wide crawl
    needed -- these are the only 3 pages confirmed live to carry real
    documents) and yields one candidate per PDF link found."""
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
            link_text = a.get_text(strip=True)
            title = link_text if link_text and link_text.lower() != "download" \
                else pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0].replace("_", " ").replace("-", " ").strip()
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
    name="dentium",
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
    classification_method="dentium_education_resources_crawl",
    default_s3_prefix=S3_PREFIX,
)
