"""
MED-EL Elektromedizinische Geraete GmbH (oem_id 10360) OemApiProfile --
Tier 1, but a two-step lookup like sterngold.py rather than a single JSON
call: medel.com runs Sitefinity CMS, and the scout's "unlabeled
same-origin JSON endpoint" evidence (`/restapi/search/suggestions`) turns
out to be a dead end for this purpose -- confirmed live 2026-08-31, it's
a type-ahead *suggestion* endpoint (`{"Suggestions": [...]}`, plain
strings, no document data at all), not a document search API.

## What was actually found (confirmed live 2026-08-31)

The real, usable search surface is Sitefinity's own server-rendered
site-search page:

    GET https://www.medel.com/search?indexCatalogue=general-index&searchQuery={term}

(query param name reverse-engineered from Search-box.min.js's own
`window.location` builder -- the widget's hidden `data-sf-role` inputs on
the page reference a `/restapi/search/suggestions` *autocomplete* route,
which is the dead end above; the actual submit action navigates the
browser straight to `/search?indexCatalogue=...&searchQuery=...` and gets
a normal, plain-`requests`-visible HTML page back with no JS needed.)

Searching a product family name (e.g. "RONDO", "SONNET 2") returns a
`div.sf-search-results` list of site pages, among them -- for every
family that has one -- a "<Family> Downloads" page under
`/support/product-support/.../downloads`. That downloads page is a
plain, server-rendered listing of that one product family's real PDFs
(Quick Guide, Product Catalogue, rehab guides, ...), each hosted either
on MED-EL's own CDN (sfc02.cdn.medel.com) or their Canto DAM
(medel.canto.global) -- both served the real `%PDF-` bytes with a plain
GET, no auth, confirmed live.

## Two-tier catalog, two very different outcomes (confirmed live)

This OEM's ~1,090-device catalog splits into two real categories:

1. **External accessories** (audio processors, batteries, coils,
   accessories -- SONNET/SONNET 2/SONNET 3, OPUS 2, RONDO/RONDO 2/RONDO 3,
   ADHEAR, SAMBA/SAMBA 2, MAESTRO fitting software, ...) each have a
   public "<Family> Downloads" page as described above. This covers the
   clear majority of the catalog (SONNET alone is 511 of 1,090 rows).

2. **Implantable electrode/implant hardware** (SYNCHRONY, SYNCHRONY 2,
   CONCERTO, PULSAR, VIBRANT SOUNDBRIDGE, BONEBRIDGE implant bodies,
   Mi12xx-prefixed electrode arrays, ...) have no public downloads page
   at all -- confirmed live: searching "SYNCHRONY" on the site search
   returns marketing/hearing-solutions pages only, and the product's own
   marketing page (`/hearing-solutions/cochlear-implants/synchrony`)
   links only to generic rehabilitation-guide pages, never a
   product-specific IFU/manual. MED-EL clearly gates implant IFUs behind
   its professional portal (myMED-EL, linked site-wide but never crawled
   here per the no-auth-bypass rule). This profile makes no attempt to
   reach that content -- these ~300-400 implant rows are expected to
   simply score zero matches, same as Baxter's Trumpf-brand exclusion or
   Philips' zero-hit OEMs; that's a correct, honest outcome, not a bug.

## The real matching problem (confirmed live) -- family-level only

Every downloads page is scoped to one product **family/generation**
("RONDO 3", "SONNET 2", "SAMBA"), not to the individual catalog SKU
(e.g. catalog row "RONDO 3 Me1553 (AXIAL) black" vs. the page's own
"RONDO 3 Quick Guide"/"RONDO 3 Product Catalogue" documents) -- there is
no per-SKU document on this site, only per-family literature. So, like
philips.py, `_candidate_terms` searches on a stripped family term (the
device's leading brand word, plus a trailing bare version number when
one immediately follows it, e.g. "OPUS" + "2" -> "OPUS 2" -- needed
because MED-EL keeps *separate* downloads pages per generation, e.g.
rondo/rondo2/rondo3, and a bare "RONDO" search must not be allowed to
silently match a "RONDO 2" or "RONDO 3" device), and only the downloads
page whose own search-result anchor text normalizes to an *exact* match
of that family term is followed -- not a substring match -- specifically
so a device that's plain "RONDO ..." (no version) doesn't get matched
against RONDO 2/RONDO 3 literature, and vice versa. Every match is
"medium" confidence for the same reason as Philips' family-word match:
the page proves the family, not the exact SKU variant.

Confirmed live 2026-08-31 across 3 families:
    RONDO 3 Me1553 (AXIAL) black  -> "RONDO 3 - Quick Guide", "RONDO 3 - Product Catalogue"
    SONNET 2 Battery Pack Cover Micro Pro, Black -> "SONNET 2 - Quick Guide"
    SAMBA BB R, AP Unit           -> "SAMBA - Downloads" family docs (SAMBA Quick Guide, SAMBA Product Catalogue)
"""
import re

from bs4 import BeautifulSoup
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_api_profile import OemApiProfile
from images_documents.oem_api_search import normalize
from images_documents.results_paths import confirmed_matches_path

OEM_IDS = [10360]  # MED-EL Elektromedizinische Geraete Gesellschaft m.b.H.
BASE_URL = "https://www.medel.com"
SEARCH_URL = f"{BASE_URL}/search"
OUT_PATH = confirmed_matches_path("med_el")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MassRxCatalogBot/1.0)"}
REQUEST_TIMEOUT = 15
S3_PREFIX = "med_el"

# Leading words that are never the real product family, seen live across
# this catalog's model_names -- packaging/color/accessory/generic words
# that would otherwise get picked as the "family" and searched for
# fruitlessly (e.g. "Mini Battery Pack for RONDO..." must skip past
# Mini/Battery/Pack/for to find the real family word "RONDO").
GENERIC_TOKENS = {
    "for", "and", "the", "with",
    "straight", "insertion", "electrode", "probe", "children", "mini",
    "battery", "batteries", "pack", "coil", "coils", "magnet", "surgical",
    "instrument", "instruments", "tray", "screwdriver", "claw", "tool",
    "kit", "removal", "replacement", "control", "unit", "units",
    "charging", "rechargeable", "configuration", "software", "system",
    "systems", "adapter", "adapters", "case", "processor", "processors",
    "download", "downloads", "product", "catalogue", "catalog", "quick",
    "guide", "test", "device", "lock", "cover", "covers", "standard",
    "pro", "max", "micro", "package", "black", "white", "blue", "grey",
    "gray", "beige", "ebony", "creme", "pink", "brown", "silver", "simply",
    "terra", "dove", "flex",
}

_DIGIT_ONLY = re.compile(r"^\d+(?:\.\d+)?$")
# og:title/anchor-text noise words to strip when deriving a downloads
# page's own family name from its search-result link text (e.g.
# "Support and help for SONNET 2 - Downloads" -> "SONNET 2").
_ANCHOR_NOISE_WORDS = {"downloads", "download", "support", "and", "help", "for"}

# Module-level cache: {normalized_term: [(downloads_url, family_name), ...]}
# -- one search-page fetch per distinct family term across the whole run,
# not per device (hundreds of devices share the same handful of families).
_search_cache = {}
# Module-level cache: {downloads_url: [candidate_dict, ...]} -- one fetch
# per distinct downloads page.
_page_cache = {}


def _family_term(model_name):
    """Extracts the device's product-family search term: its leading
    non-generic alpha word (e.g. "RONDO", "SONNET"), plus a trailing bare
    version number immediately following it when present (e.g. "OPUS" +
    "2" -> "OPUS 2") -- see module docstring for why the version number
    matters (MED-EL keeps separate per-generation downloads pages)."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9]*", model_name or "")
    for i, w in enumerate(words):
        if w.isalpha() and len(w) >= 4 and w.lower() not in GENERIC_TOKENS:
            if i + 1 < len(words) and _DIGIT_ONLY.match(words[i + 1]):
                return f"{w} {words[i + 1]}"
            return w
    return None


def _candidate_terms(model_number, model_name):
    """Only the stripped family term is searched -- see module docstring
    for why a per-SKU search is pointless here (no per-SKU document
    exists on this site at all)."""
    term = _family_term(model_name)
    return [term] if term else []


def _extract_anchor_family_name(anchor_text):
    """Strips generic wrapper words ("Support and help for ... -
    Downloads") from a downloads-page search-result anchor's own text,
    leaving just its family name (e.g. "SONNET 2")."""
    words = re.split(r"\s+", anchor_text.strip())
    kept = [w for w in words if w.strip("-—") and w.lower().strip("-—") not in _ANCHOR_NOISE_WORDS]
    return " ".join(kept).strip(" -—")


def _find_downloads_pages(session, term):
    """One site-search fetch for `term`, returning every
    (downloads_url, family_name) pair from the results whose family_name
    normalizes to an *exact* match of `term` -- not substring, so
    e.g. "RONDO" never pulls in the separate "RONDO 2"/"RONDO 3" pages
    (see module docstring). Cached per term for the life of the run."""
    norm_term = normalize(term)
    if norm_term in _search_cache:
        return _search_cache[norm_term]

    try:
        resp = session.get(SEARCH_URL, params={"indexCatalogue": "general-index", "searchQuery": term},
                            headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        print(f"med_el search {term!r}: request failed ({exc})", flush=True)
        _search_cache[norm_term] = []
        return []
    if resp.status_code != 200:
        _search_cache[norm_term] = []
        return []

    soup = BeautifulSoup(resp.text, "lxml")
    pages = []
    seen = set()
    for a in soup.select("div.sf-search-results a[href]"):
        href = a.get("href", "")
        if "downloads" not in href.lower():
            continue
        family_name = _extract_anchor_family_name(a.get_text(strip=True))
        if normalize(family_name) != norm_term:
            continue
        if href in seen:
            continue
        seen.add(href)
        pages.append((href, family_name))
    _search_cache[norm_term] = pages
    return pages


def _discover_page_candidates(session, downloads_url, family_name):
    """One fetch of a single family's downloads page, yielding one
    candidate dict per real document block on it -- each block is a
    `div.sf-Long-text` carrying a document-type `<h3>` (e.g. "Quick
    Guide", "Product Catalogue") and a PDF `<a href>`. Title is built as
    "<family> - <doc type>" since the doc-type heading alone is often
    generic ("Quick Guide") -- prefixing the family name is what lets
    later substring matching work at all. Cached per downloads_url."""
    if downloads_url in _page_cache:
        return _page_cache[downloads_url]

    try:
        resp = session.get(downloads_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        print(f"med_el downloads page {downloads_url}: request failed ({exc})", flush=True)
        _page_cache[downloads_url] = []
        return []
    if resp.status_code != 200:
        _page_cache[downloads_url] = []
        return []

    soup = BeautifulSoup(resp.text, "lxml")
    candidates = []
    seen_urls = set()
    for block in soup.select("div.sf-Long-text"):
        a = block.find("a", href=True)
        if not a:
            continue
        href = a["href"]
        if ".pdf" not in href.lower() and "content-type=application%2fpdf" not in href.lower():
            continue
        if href in seen_urls:
            continue
        seen_urls.add(href)
        h3 = block.find("h3")
        doc_type = h3.get_text(strip=True) if h3 else "Document"
        title = f"{family_name} - {doc_type}" if doc_type else family_name
        candidates.append({"title": title, "url": href, "found_on_url": downloads_url,
                            "family_name": family_name})
    _page_cache[downloads_url] = candidates
    return candidates


def _search_term(session, term):
    """Two-step lookup (same shape as sterngold.py's Algolia-then-page
    walk): find every downloads page whose family exactly matches `term`
    (usually zero or one page), then yield every document candidate on
    it (cached, so a family shared by many devices is only crawled
    once)."""
    for downloads_url, family_name in _find_downloads_pages(session, term):
        for candidate in _discover_page_candidates(session, downloads_url, family_name):
            yield candidate


def _match_result(norm_term, r, term=None):
    """Every match here is a family-level match, never a per-SKU proof
    (see module docstring) -- always "medium" confidence, same reasoning
    as philips.py's family-word match. `_search_term` already guarantees
    every candidate it yields came from a downloads page whose family
    exactly matches the search term, so any candidate reaching here is
    already a confirmed family match; this just re-derives the matched
    substring for the record."""
    title = r.get("title") or ""
    if norm_term and norm_term in normalize(title):
        return "title", title, "medium"
    return None


def _doc_id(r):
    return r["url"]


def _doc_title(r):
    return r["title"]


def _extra_fields(r):
    return {"url": r["url"], "found_on_url": r["found_on_url"], "family_name": r["family_name"]}


def _build_source_url(m):
    return m["url"]


def _download(m, session):
    return download_pdf(m["url"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    title_l = (m.get("title") or "").lower()
    if "quick guide" in title_l or "ifu" in title_l or "instruction" in title_l:
        return "IFU"
    if "catalogue" in title_l or "catalog" in title_l:
        return "Specification Sheet"
    result = classify_document(url=m["url"], title=m["title"])
    return result[0] if result else "Specification Sheet"


def _s3_key_for(m):
    return m["url"].rsplit("/", 1)[-1].split("?")[0] or f"{m['document_id']}.pdf"


PROFILE = OemApiProfile(
    name="med_el",
    oem_ids=OEM_IDS,
    out_path=OUT_PATH,
    candidate_terms=_candidate_terms,
    search_term=_search_term,
    match_result=_match_result,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=5,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="med_el_sitefinity_family_downloads",
    default_s3_prefix=S3_PREFIX,
)
