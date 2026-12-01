"""
Generic, sitemap-driven Tier 2 (OemCrawlProfile) factory -- the config-
only path for onboarding a new HTML-crawl vendor without hand-writing a
bespoke discover_candidates()/match_candidate() pair per file, per
CLAUDE.md's "extract into a shared/reusable component when used more than
3 times" rule. profiles/grason_stadler.py and
profiles/advanced_orthopaedic_solutions.py each hand-wrote their own
per-vendor crawl walk because each needed real, vendor-specific judgment
calls (Grason-Stadler's category-page taxonomy, AOS's single /ifu hub
page) -- this module is for the ~880 remaining Tier 2 candidates
(2026-09-01's full OEM scout) where no such per-vendor judgment call has
been made yet, and a uniform "walk the sitemap, follow every page once,
collect PDF links, match by token overlap" pass is enough of a starting
point to find out which vendors are worth that deeper hand-tailored
treatment.

## Why sitemap-driven, not category-path-driven

Grason-Stadler's CATEGORY_PATHS approach requires knowing the vendor's
own site structure in advance (a human decision made by looking at the
site). A sitemap.xml is already a full, vendor-declared list of every
page worth crawling -- the exact structural signal oem_tier_scout.py used
to flag these OEMs as Tier 2 candidates in the first place (robots.txt-
declared sitemap, confirmed live). Walking it directly needs no per-
vendor path guessing.

## Bounds (deliberate, not tuning knobs to raise later without re-checking)

A large corporate site's sitemap can have tens of thousands of URLs;
crawling all of them per vendor across ~880 vendors is not a reasonable
use of either this project's time or the target sites' bandwidth. Hard
caps below (MAX_SITEMAP_INDEX_CHILDREN, MAX_PAGES_TO_CRAWL,
PER_REQUEST_TIMEOUT) mean a mega-site's crawl is deliberately partial --
this scan is a triage pass to find which vendors have a small, real
document set reachable this way (like AOS's single-page win), not a
promise of full coverage. A vendor whose real documents sit past the cap
is a candidate for the same kind of hand-tailored profile Grason-Stadler/
AOS got, not a bug in this module.
"""
import re
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from images_documents.classification import classify_document
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile

REQUEST_TIMEOUT = 10
MAX_SITEMAP_INDEX_CHILDREN = 15  # cap on how many child sitemaps a <sitemapindex> is allowed to fan out to
MAX_URLS_FROM_SITEMAP = 800      # cap on total <loc> URLs collected across all sitemap file(s)
MAX_PAGES_TO_CRAWL = 150         # cap on non-PDF pages actually fetched looking for PDF links
CRAWL_DELAY = 0.15               # polite pacing between page fetches
MAX_CRAWL_SECONDS = 90           # wall-clock budget for the page-crawl loop -- a page-count cap alone
                                  # isn't enough when many pages are slow/unresponsive rather than fast
                                  # 404s; confirmed live this matters (a single vendor's crawl otherwise
                                  # ran past a 120s smoke-test timeout). Runs the batch scan across ~880
                                  # vendors in bounded, predictable time instead of one slow site stalling
                                  # the whole queue.

# Page-URL keywords very unlikely to lead to a device document -- skipped
# before fetching to keep the MAX_PAGES_TO_CRAWL budget on pages that
# might actually have one. Deliberately narrow (news/blog/legal/cart
# boilerplate every corporate site has), not a guess at product-page
# shape, which varies too much per vendor to denylist safely.
SKIP_URL_KEYWORDS = (
    "/blog/", "/news/", "/press/", "/careers/", "/jobs/", "/privacy",
    "/terms", "/cookie", "/cart", "/checkout", "/login", "/account",
    "/search?", "/tag/", "/author/", "/wp-json/", "/feed/",
)

# Generic corporate/document vocabulary that shows up in nearly every
# page title and nearly every device name regardless of vendor -- a
# starting stoplist any per-vendor GENERIC_TOKENS extension (see
# make_sitemap_profile's extra_generic_tokens param) adds to, not
# replaces. Includes common product-line modifier words ("plus", "pro",
# "max", ...) that are too weak to count as a distinguishing match alone
# -- confirmed live 2026-09-01 on Surgical Specialties México: "plus"
# (from "Sharpoint Plus 6-0...") alone matched a generic "Sharpoint
# Catalog" link, a real brand-catalog PDF but not evidence this
# *specific* 6-0 suture variant is documented there any more than any
# other Sharpoint product would be.
BASE_GENERIC_TOKENS = {
    "the", "and", "for", "with", "system", "systems", "device", "devices",
    "medical", "product", "products", "instructions", "instruction", "use",
    "guide", "manual", "manuals", "brochure", "datasheet", "specification",
    "sheet", "sheets", "home", "page", "pdf", "download", "downloads",
    "plus", "pro", "max", "mini", "advanced", "premium", "classic", "series",
    "line", "new", "original", "standard", "select", "elite",
}

# Candidate PDF link text that's pure site-navigation boilerplate, not a
# real per-document title -- confirmed live 2026-09-01 on the same
# Surgical Specialties México crawl: "Browse catalog", "Explore our
# catalog", "View full portfolio" all point at a shared, general catalog
# PDF/page, and (via the vendor-name-token exclusion) started matching on
# the vendor's own brand word alone -- real evidence of "this vendor has
# a catalog," not "this specific device has a document." Filtered out at
# discovery time so they never become confirmable candidates, the same
# "positive per-device evidence only" stance BASE_GENERIC_TOKENS takes.
NAV_BOILERPLATE_TITLE_RE = re.compile(
    r"^(browse|view|explore|see|download|read|click|learn)\b.{0,30}"
    r"(catalog|portfolio|more|here|brochure)s?\.?$",
    re.IGNORECASE,
)


def _fetch(session, url):
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    return resp


def _fetch_sitemap(session, url):
    """Same as _fetch but tolerant of a non-200 status when the body is
    genuinely valid sitemap XML -- confirmed live 2026-09-01 on
    majordental.com: a WordPress caching-plugin misconfiguration serves
    its real wp-sitemap.xml/wp-sitemap-index.xml content with an HTTP 404
    status line. A strict 200-only check silently discarded real,
    fetchable sitemap data here; this only relaxes the check for content
    that actually parses as <urlset>/<sitemapindex> XML, not for
    arbitrary error pages that happen to return XML content-type."""
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return None
    if resp.status_code == 200:
        return resp
    head = resp.text[:2000].lower()
    if "<sitemapindex" in head or "<urlset" in head:
        return resp
    return None


def _collect_sitemap_urls(session, sitemap_url):
    """Fetches sitemap_url; if it's a <sitemapindex>, recurses into up to
    MAX_SITEMAP_INDEX_CHILDREN child sitemaps. Returns a deduped list of
    <loc> URLs, capped at MAX_URLS_FROM_SITEMAP total."""
    urls = []
    seen = set()

    def _walk(url, depth):
        if len(urls) >= MAX_URLS_FROM_SITEMAP or depth > 2:
            return
        resp = _fetch_sitemap(session, url)
        if resp is None:
            return
        text = resp.text
        if "<sitemapindex" in text[:2000].lower():
            children = re.findall(r"<loc>([^<]+)</loc>", text)[:MAX_SITEMAP_INDEX_CHILDREN]
            for child in children:
                if len(urls) >= MAX_URLS_FROM_SITEMAP:
                    return
                _walk(child.strip(), depth + 1)
        else:
            for loc in re.findall(r"<loc>([^<]+)</loc>", text):
                loc = loc.strip()
                if loc not in seen:
                    seen.add(loc)
                    urls.append(loc)
                if len(urls) >= MAX_URLS_FROM_SITEMAP:
                    return

    _walk(sitemap_url, 0)
    return urls


def _title_from_pdf_filename(url):
    name = url.rsplit("/", 1)[-1]
    name = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"[_-]?[0-9a-f]{8,}$", "", name)  # trailing content hash, if any
    return name.replace("_", " ").replace("-", " ").strip().title()


def _make_discover_candidates(base_url, sitemap_url):
    def _discover_candidates(session):
        """One-time crawl: walk the sitemap (direct PDF entries counted
        for free), then fetch every remaining non-PDF page up to
        MAX_PAGES_TO_CRAWL looking for PDF links, yielding one candidate
        per unique PDF found with the page title it was found on as
        match context."""
        all_urls = _collect_sitemap_urls(session, sitemap_url)
        pdf_urls_from_sitemap = [u for u in all_urls if u.lower().endswith(".pdf")]
        page_urls = [
            u for u in all_urls
            if not u.lower().endswith(".pdf")
            and not any(kw in u.lower() for kw in SKIP_URL_KEYWORDS)
        ][:MAX_PAGES_TO_CRAWL]

        seen_pdf_urls = set()

        for pdf_url in pdf_urls_from_sitemap:
            if pdf_url in seen_pdf_urls:
                continue
            seen_pdf_urls.add(pdf_url)
            yield {"title": _title_from_pdf_filename(pdf_url), "url": pdf_url, "found_on_url": sitemap_url}

        crawl_start = time.time()
        for page_url in page_urls:
            if time.time() - crawl_start > MAX_CRAWL_SECONDS:
                break
            time.sleep(CRAWL_DELAY)
            resp = _fetch(session, page_url)
            if resp is None:
                continue
            soup = BeautifulSoup(resp.text, "lxml")
            page_title_tag = soup.title
            page_title = page_title_tag.get_text(strip=True) if page_title_tag else ""
            h1 = soup.find("h1")
            h1_text = h1.get_text(strip=True) if h1 else ""
            match_haystack = " ".join(filter(None, [page_title, h1_text, page_url]))

            for a in soup.find_all("a", href=True):
                href = a["href"]
                if ".pdf" not in href.lower():
                    continue
                pdf_url = urljoin(base_url, href)
                if pdf_url in seen_pdf_urls:
                    continue
                seen_pdf_urls.add(pdf_url)
                link_text = a.get_text(strip=True)
                # Boilerplate nav text ("View full portfolio") treated as
                # if empty -- falls back to the filename-derived title,
                # same as when there's no link text at all, rather than
                # letting a generic CTA label stand in as if it were this
                # PDF's real title (see NAV_BOILERPLATE_TITLE_RE docstring).
                if link_text and NAV_BOILERPLATE_TITLE_RE.match(link_text):
                    link_text = ""
                title = link_text if link_text else _title_from_pdf_filename(pdf_url)
                yield {"title": title, "url": pdf_url, "found_on_url": page_url,
                       "match_haystack": match_haystack}

    return _discover_candidates


def _make_match_candidate(extra_generic_tokens):
    generic = BASE_GENERIC_TOKENS | (extra_generic_tokens or set())

    def _match_candidate(device, candidate):
        """Token-overlap only (no whole-substring pass -- confirmed
        across grason_stadler.py/advanced_orthopaedic_solutions.py that a
        vendor's real product-family names rarely appear as an exact
        substring of a marketing model_name, and this module has no
        per-vendor human judgment call to add a substring pass safely).
        Matches against the PDF title AND the page it was found on
        (match_haystack, when the candidate came from a crawled page
        rather than a direct sitemap PDF entry) -- a page's title/URL
        slug is often a better product-name signal than an opaque PDF
        filename alone."""
        device_tokens = (_tokenize(device["model_number"]) | _tokenize(device["model_name"])) - generic
        if not device_tokens:
            return None
        haystack = candidate.get("match_haystack") or candidate["title"]
        haystack_tokens = _tokenize(haystack) - generic
        shared = {t for t in (device_tokens & haystack_tokens) if len(t) >= 4}
        if not shared:
            return None
        term = sorted(shared)[0]
        return {"search_term": f"token:{term}", "match_field": "sitemap_crawl_token", "matched_value": term}

    return _match_candidate


def _oem_name_tokens(oem_name):
    """Every distinguishing word (>=4 chars) in the OEM's own registered
    name -- auto-excluded from matching for every vendor built through
    this factory. Confirmed live 2026-09-01 on Major Prodotti Dentari:
    the vendor's own company name ("MAJOR") is both a house-brand prefix
    on nearly every device's model_name AND present on nearly every
    crawled page (site header/branding/footer), so without this exclusion
    almost every device "matches" almost every page on the word "major"
    alone -- 4,908 near-meaningless matches confirmed live before this
    fix, all sharing that one token, none reflecting a real per-device
    document match. Applies to every vendor built via make_sitemap_profile
    (not an opt-in a caller could forget), since this failure mode is
    generic to the whole batch, not specific to one vendor."""
    return {t for t in _tokenize(oem_name) if len(t) >= 4}


def make_sitemap_profile(name, oem_ids, base_url, sitemap_url, out_path,
                          s3_prefix, oem_name="", extra_generic_tokens=None,
                          checkpoint_every=100, max_matches_per_device=3):
    """
    Builds a fully-generic OemCrawlProfile for one vendor from config
    alone -- no per-vendor Python beyond this one call. See module
    docstring for the crawl/match strategy and its deliberate bounds.

    `oem_name`: the OEM's registered catalog name -- its own distinguishing
    words are auto-excluded from matching (see _oem_name_tokens) since
    they trivially co-occur on nearly every device and nearly every page
    for a house-branded vendor. Always supply this when calling from a
    batch driver; only safe to omit for a one-off smoke test.

    `extra_generic_tokens`: an optional further per-vendor set of
    additional stopwords beyond the auto-derived company-name set -- the
    one piece of real per-vendor human judgment this generic path still
    allows, for a vendor-specific false positive _oem_name_tokens can't
    anticipate (e.g. a common English word that happens to be this
    vendor's own product-category name).
    """
    all_extra_tokens = _oem_name_tokens(oem_name) | (extra_generic_tokens or set())
    def _download(m, session):
        return download_pdf(m["document_id"], session=session, timeout=30)

    def _classify(m):
        result = classify_document(url=m["document_id"], title=m["title"])
        return result[0] if result else "Specification Sheet"

    return OemCrawlProfile(
        name=name,
        oem_ids=oem_ids,
        out_path=out_path,
        discover_candidates=_make_discover_candidates(base_url, sitemap_url),
        match_candidate=_make_match_candidate(all_extra_tokens),
        doc_id=lambda c: c["url"],
        doc_title=lambda c: c["title"],
        extra_fields=lambda c: {"found_on_url": c.get("found_on_url", "")},
        checkpoint_every=checkpoint_every,
        max_matches_per_device=max_matches_per_device,
        build_source_url=lambda m: m["document_id"],
        download=_download,
        classify=_classify,
        s3_key_for=lambda m: m["document_id"].rsplit("/", 1)[-1],
        classification_method="sitemap_crawl_generic",
        default_s3_prefix=s3_prefix,
    )
