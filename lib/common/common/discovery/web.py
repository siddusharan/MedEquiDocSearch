"""
Whole-web product/site search via Startpage, shared by every tool that
needs a paced fallback search: cost's Tier B (via cost.discovery.web,
which wraps this with price extraction), address's Tier 2
(common.discovery.oem_domain.find_domain_via_search), and
images_documents' Tier B (photo page discovery).

WHY STARTPAGE:
It proxies Google's results but, unlike Bing/DuckDuckGo's scriptable
endpoints, it tolerates a *paced* automated batch (verified: 15 consecutive
queries at 2.5s spacing, 0 blocks) and returns real organic external links.
That gives us coverage the Shopify-distributor tier can't: OEM sites,
resale/aggregator pages (PicClick, DOTmed), and niche distributors -- exactly
the specialized medical devices that general storefronts don't stock.

The module is deliberately polite: a single shared Session and a global
minimum-interval throttle (shared process-wide across every caller, all
tools included) so that even if callers parallelize, Startpage sees a
steady, human-ish request rate. There is no proxy rotation or CAPTCHA
solving wired into this module today; if Startpage starts refusing, slowing
down is the first thing to try. See PRODUCTION_PLAN.md section 4.1.

search_web(query) -> [(title, url)]  organic results, ads/junk filtered.
"""
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .. import config
from ..throttle import Throttle

HEADERS = {
    **config.SHARED_HTTP_HEADERS,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
MIN_INTERVAL = 2.5   # seconds between Startpage requests (global throttle)
SEARCH_TIMEOUT = 15

# Aggregator/search/social hosts that aren't a single product page.
JUNK_HOSTS = (
    "startpage.com", "google.", "bing.", "duckduckgo.", "youtube.", "facebook.",
    "pinterest.", "linkedin.", "instagram.", "wikipedia.", "reddit.", "x.com",
    "twitter.", "fda.gov", "accessdata.fda", "accessgudid", "nih.gov",
)

_session = requests.Session()
_session.headers.update(HEADERS)
_throttle = Throttle(MIN_INTERVAL)


def search_web(query, max_results=8):
    """Return [(title, url)] organic external results for a query."""
    _throttle.wait()
    try:
        resp = _session.get(
            "https://www.startpage.com/sp/search",
            params={"query": query}, timeout=SEARCH_TIMEOUT,
        )
    except requests.RequestException:
        return []
    if resp.status_code != 200 or "captcha" in resp.text.lower():
        return []

    soup = BeautifulSoup(resp.text, "lxml")
    seen, results = set(), []
    # a.result-link is Startpage's organic result anchor (verified live).
    for a in soup.select("a.result-link, a.result-title"):
        href = a.get("href")
        if not href or not href.startswith("http"):
            continue
        host = urlparse(href).netloc.lower()
        if not host or any(j in host for j in JUNK_HOSTS):
            continue
        if href in seen:
            continue
        seen.add(href)
        results.append((a.get_text(" ", strip=True), href))
        if len(results) >= max_results:
            break
    return results


if __name__ == "__main__":
    for q in ["Lantz Stat-A-Dyne Wrist price", "Pedicraft Stay Safe Bed 34810 price"]:
        results = search_web(q)
        print(f"\n'{q}' -> {len(results)} results")
        for title, url in results:
            print(f"   {title[:60]:60s}  {url}")
