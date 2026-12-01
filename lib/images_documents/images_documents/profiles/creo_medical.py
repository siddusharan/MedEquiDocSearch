"""
Creo Medical Limited (oem_id 1993) OemCrawlProfile -- Tier 2 (no JSON
search API, crawl the site instead). Discovered live 2026-08-20 starting
from creomedical.com's homepage, a MODX/PHP site (`window.consentFriend`
+ MODX's `manager/`/`connectors/` paths in robots.txt) whose own products
listing page (/en/products/) renders its product grid client-side from an
un-reverse-engineered ajax call (a `<script type="text/html"
id="product-template">` with unrendered `<%= link %>`/`<%= product_name
%>` placeholders, confirmed live -- no inline JSON payload or discoverable
data endpoint found backing it), so that page itself isn't usable as a
candidate source.

## What was found instead (confirmed live 2026-08-20)

robots.txt points at a real XML sitemap (`https://www.creomedical.com/en/
sitemap.xml`, distinct from the dead `/sitemap.xml` at the bare domain
root) that *does* list Creo's own product detail pages in plain `<loc>`
tags -- e.g. `/en/kamaptive-technology/microblate-fine`,
`/en/kamaptive-technology/speedboat-notch`, `/en/speedboat-ultraslim`.
Each of those pages is plain server-rendered HTML with a direct PDF link
to that product's real IFU (confirmed live across all 6 tried:
`ifu_generator-croma_...pdf`, `ifu_microblate-fine_...pdf`,
`ifu_spydrblade-flex_...pdf`, `ifu_speedboat-ultraslim_notch_...pdf`
appearing identically on both the `speedboat-notch` and
`speedboat-ultraslim` pages -- the two products share one combined
IFU/instrument family, matching the catalog's own "Speedboat Notch" +
"Speedboat UltraSlim" naming). Only `microblate-flex`'s page carried no
PDF live at check time.

## Scope: sitemap-filtered, not a full site crawl

The real sitemap lists ~350 URLs, the overwhelming majority of which are
news/case-study/webinar pages and *other companies'* distributed products
(`/en/products/sonoscape`, `/en/products/wiscope-ureteroscope`, etc. --
Creo Medical is itself also a distributor for some third-party endoscopy
accessories, confirmed by browsing a sample of these; none of them are
this OEM's own catalog family). `_relevant_sitemap_urls` filters the
sitemap down to the `/en/kamaptive-technology/*` product-family namespace
(where Creo's own energy-device product pages consistently live) plus one
top-level exception, `/en/speedboat-ultraslim` (this device's page sits
directly under `/en/`, not under `/kamaptive-technology/`, confirmed
live) -- cheap and precise instead of fetching ~350 mostly-irrelevant
pages per run.
"""
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import candidate_terms as _candidate_terms
from images_documents.matching_helpers import confidence_for as _shared_confidence_for
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 1993  # CREO MEDICAL LIMITED
BASE_URL = "https://www.creomedical.com"
SITEMAP_URL = "https://www.creomedical.com/en/sitemap.xml"
KAMAPTIVE_PREFIX = "/en/kamaptive-technology/"
TOP_LEVEL_EXTRA_PATHS = ("/en/speedboat-ultraslim",)
OUT_PATH = confirmed_matches_path("creo_medical")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "creo_medical"

GENERIC_TOKENS = {
    "creo", "medical", "the", "and", "for", "with", "device", "system",
    "instrument", "technology", "advanced", "energy", "platform",
    # "speedboat"/"flex" are shared by *multiple* distinct product-family
    # pages here (Notch/UltraSlim/Inject all "Speedboat"; MicroBlate/
    # SpydrBlade both "...Flex") -- letting either count as the *only*
    # shared token would cross-match one device to a sibling family's
    # documents (confirmed live: without this, "Speedboat Notch Short"
    # token-matched Speedboat Inject/UltraSlim/Croma pages on "speedboat"
    # alone). The real distinguishing word ("notch"/"microblate"/...) is
    # deliberately left out of this stoplist.
    "speedboat", "flex",
}


def _confidence_for(term):
    """"high" only for a genuinely long/specific matched term (>=8
    normalized chars, e.g. "SuperLine II"/"Speedboat Ultraslim") or one
    carrying a digit (a real identifier, e.g. "AB1 Instrument"); every
    short, bare word (a single generic-looking token like "Notch") is
    "medium" -- it can't prove the exact catalog device row the way a
    longer/specific match can, same reasoning as smith_nephew.py's
    family-word matches and wordpress_rest.py's identifier_gated rule.
    General-case scoring lives in matching_helpers.confidence_for; this
    wraps it with the one vendor-specific override below."""
    norm = _normalize(term.replace("token:", "", 1) if term.startswith("token:") else term)
    if norm == "creomedical":
        # the company name itself, not a product identifier -- some
        # catalog rows for this OEM carry "Creo Medical" verbatim as
        # model_name (a data quirk, not a real product name), and it
        # would trivially substring-match every page's own title suffix
        # ("... | Creo Medical") -- never a distinguishing signal.
        return "medium"
    return _shared_confidence_for(term)


def _relevant_sitemap_urls(session):
    try:
        resp = session.get(SITEMAP_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        print(f"sitemap fetch failed ({exc})", flush=True)
        return []
    if resp.status_code != 200:
        print(f"sitemap fetch: HTTP {resp.status_code}", flush=True)
        return []
    locs = re.findall(r"<loc>([^<]+)</loc>", resp.text)
    urls = [u for u in locs if urljoin(BASE_URL, KAMAPTIVE_PREFIX) in u
            and u.rstrip("/") != urljoin(BASE_URL, KAMAPTIVE_PREFIX).rstrip("/")]
    urls += [urljoin(BASE_URL, p) for p in TOP_LEVEL_EXTRA_PATHS]
    return sorted(set(urls))


def _discover_candidates(session):
    """Crawls the sitemap once, filters to Creo's own product-family
    pages (see module docstring), then follows each and yields one
    candidate per real PDF link found on it."""
    seen_urls = set()
    product_pages = _relevant_sitemap_urls(session)
    print(f"creo_medical: {len(product_pages)} relevant product page(s) from sitemap", flush=True)

    for page_url in product_pages:
        try:
            resp = session.get(page_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            print(f"  {page_url}: request failed ({exc}), skipping", flush=True)
            continue
        if resp.status_code != 200:
            continue

        soup = BeautifulSoup(resp.text, "lxml")
        page_title = soup.title.get_text(strip=True) if soup.title else ""
        product_slug = page_url.rstrip("/").rsplit("/", 1)[-1]

        for a in soup.find_all("a", href=True):
            href = a["href"]
            if ".pdf" not in href.lower():
                continue
            pdf_url = urljoin(BASE_URL, href)
            if pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            filename = pdf_url.rsplit("/", 1)[-1].rsplit(".pdf", 1)[0]
            title = f"{page_title} -- {filename}" if page_title else filename
            yield {
                "title": title,
                "url": pdf_url,
                "found_on_url": page_url,
                "product_slug": product_slug,
                "match_haystack": f"{page_title} {product_slug} {filename}",
            }


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    terms = _candidate_terms(model_number, model_name)
    if not terms:
        return None

    haystack = _normalize(candidate["match_haystack"])
    hit = None
    for term in terms:
        norm_term = _normalize(term)
        if norm_term and len(norm_term) >= 4 and norm_term in haystack:
            hit = term
            break

    if not hit:
        device_tokens = (_tokenize(model_number) | _tokenize(model_name)) - GENERIC_TOKENS
        haystack_tokens = _tokenize(candidate["match_haystack"]) - GENERIC_TOKENS
        shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 4}
        if shared:
            hit = f"token:{sorted(shared)[0]}"

    if not hit:
        return None

    return {"search_term": hit, "match_field": "product_page_match", "matched_value": hit,
            "confidence": _confidence_for(hit)}


def _doc_id(c):
    return c["url"]


def _doc_title(c):
    return c["title"]


def _extra_fields(c):
    return {"url": c["url"], "found_on_url": c["found_on_url"], "product_slug": c["product_slug"]}


def _build_source_url(m):
    return m["url"]


def _download(m, session):
    return download_pdf(m["url"], session=session, headers=HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["url"], title=m["title"])
    return result[0] if result else "IFU"  # every real hit found live was an IFU PDF (see docstring)


def _s3_key_for(m):
    return m["url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="creo_medical",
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
    classification_method="creo_medical_sitemap_product_page_crawl",
    default_s3_prefix=S3_PREFIX,
)
