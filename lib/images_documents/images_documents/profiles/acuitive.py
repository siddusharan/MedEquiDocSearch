"""
Acuitive Technologies, Inc. (oem_id 7931) OemCrawlProfile -- Tier 2 (no
JSON search API, crawl the site instead). Discovered live 2026-08-31
starting from the scout's evidence_url (acuitivetech.com/literature),
which turned out to carry only third-party journal-article links (Wiley,
PNAS, Science, ScienceDirect), not this OEM's own device documents.

## What was found (confirmed live 2026-08-31)

acuitivetech.com is a small Wix-built marketing site with no search
index, but each of its four product-family pages embeds its own real
PDF downloads directly in the page's initial HTML (confirmed live: plain
`requests`, no JS needed, every PDF href is a static
`/_files/ugd/<hash>.pdf` Wix media link):

    https://www.acuitivetech.com/citrelock-acl          (4 PDFs)
    https://www.acuitivetech.com/citrefix               (1 PDF)
    https://www.acuitivetech.com/citregraft              (4 PDFs, 1 of which
                                                            is a third-party
                                                            "SCIENTIFIC ARTICLE"
                                                            reprint, not this
                                                            OEM's own document)
    https://www.acuitivetech.com/citrelock-foot-ankle    (3 PDFs, 1 of which
                                                            is likewise a
                                                            "SCIENTIFIC ARTICLE"
                                                            reprint)

(/citrebridge and /products were checked live and carry zero PDF links --
CitreBridge has no catalog device rows for this OEM either, so that's
consistent, not a gap.)

Real-document check (2026-08-31, by extracting each PDF's own first-page
text since none of these links carry meaningful anchor text -- Wix
renders them as icon-only buttons): the citrelock-acl page surfaces a
"CITRELOCK ACL" brochure, a second "CITRELOCK® ACL" surgical-technique
PDF, "CITRELOCK® ACL - INSTRUCTIONS FOR USE", and a "Reusable
Instruments" cleaning/sterilization PDF; citrefix surfaces its own
"SCIENTIFIC ARTICLE" (kept -- CitreFix's own supporting literature, not a
generic unrelated one); citregraft surfaces two "CITREGRAFT" brochures
and a "CITREGRAFT® INSTRUCTIONS FOR USE"; citrelock-foot-ankle surfaces
"ME-008 Rev00" (a CitreLock Xpress-specific document, confirmed by its
own body text) and a "CITRELOCK" brochure. These are all real,
product-family-specific documents for this OEM's own resorbable
implant lines, not marketing filler.

## The real matching problem

Like Dentium (profiles/dentium.py), Acuitive's own catalog rows here are
almost entirely instrument/implant *components* of one of four named
product families (CitreLock ACL, CitreLock Foot & Ankle/Xpress, CitreFix,
CitreGraft) rather than named products with their own per-SKU literature
-- e.g. "40-103-0061 Citrelock ACL 6mm Femoral Drill Guide, Straight Tip"
has no document of its own, only the CitreLock ACL family's IFU/brochure/
technique-guide PDFs do. Unlike Dentium's mixed-bag matching problem,
here the crawl itself already segments candidates by family (one page
per family, confirmed live each page's PDFs are all that family's own
documents), so `_family_of()` classifies each device by which family
name appears in its model_name, and `_match_candidate` only ever matches
a candidate crawled from that same family's page -- no cross-family
substring/token matching attempted, since a component's own name (e.g.
"Drill Guide") never appears in any of these family-level document
titles anyway. Confidence is "medium" throughout: every match is a real,
verified-live family document, but proves the family, not the exact
SKU/component, same reasoning as Philips' family-word matches
(profiles/philips.py).
"""
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 7931  # Acuitive Technologies, Inc.
BASE_URL = "https://www.acuitivetech.com"

# One page per product family -- each page's PDFs are already scoped to
# that family (confirmed live), so the crawl carries the family label
# directly instead of needing to re-derive it from title text.
CRAWL_PAGES = (
    ("/citrelock-acl", "citrelock_acl"),
    ("/citrelock-foot-ankle", "citrelock_fa"),
    ("/citrefix", "citrefix"),
    ("/citregraft", "citregraft"),
)
OUT_PATH = confirmed_matches_path("acuitive")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 20
S3_PREFIX = "acuitive"


def _family_of(model_name):
    """Classifies a catalog device's model_name into one of the four
    Acuitive product families this site has document pages for, or None
    if it matches none (e.g. the one-off "Citregen Tendon Sizing Kit"
    row, confirmed live to have no CitreGraft-line document covering
    it). Order matters: "citrelock" + "acl" together must be checked
    before bare "citrelock" (the CitreLock Foot & Ankle/Xpress line),
    since every ACL model_name also contains the bare "citrelock"
    substring."""
    name = (model_name or "").lower()
    if "citrelock" in name and "acl" in name:
        return "citrelock_acl"
    if "citrelock" in name:
        return "citrelock_fa"
    if "citrefix" in name:
        return "citrefix"
    if "citregraft" in name:
        return "citregraft"
    return None


def _pdf_title(resp_bytes):
    """Best-effort first-line title extracted from a PDF's own first
    page -- these Wix buttons carry no anchor text at all (confirmed
    live), so the title has to come from the document itself."""
    try:
        from pypdf import PdfReader
    except ImportError:
        from PyPDF2 import PdfReader
    import io
    try:
        reader = PdfReader(io.BytesIO(resp_bytes))
        text = (reader.pages[0].extract_text() or "").strip()
        return text.splitlines()[0][:120] if text else None
    except Exception:
        return None


def _discover_candidates(session):
    """Crawls the fixed, small CRAWL_PAGES list once (no site-wide crawl
    needed -- these are the only 4 pages confirmed live to carry real
    device documents for this OEM) and yields one candidate per PDF link
    found, tagged with the page's own product family."""
    seen_urls = set()
    for path, family in CRAWL_PAGES:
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
            title = link_text
            if not title:
                try:
                    pdf_resp = session.get(pdf_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
                    title = _pdf_title(pdf_resp.content)
                except requests.RequestException:
                    title = None
            if not title:
                title = pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0]

            yield {"title": title, "url": pdf_url, "found_on_url": page_url, "family": family}


def _match_candidate(device, candidate):
    family = _family_of(device["model_name"])
    if not family or family != candidate["family"]:
        return None
    return {
        "search_term": family,
        "match_field": "product_family",
        "matched_value": candidate["family"],
        "confidence": "medium",
    }


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {"url": c["url"], "found_on_url": c["found_on_url"], "family": c["family"]}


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
    name="acuitive",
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
    classification_method="acuitive_product_family_page_crawl",
    default_s3_prefix=S3_PREFIX,
)
