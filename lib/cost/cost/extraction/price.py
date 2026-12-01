"""
Structured price extraction from an arbitrary product page.

Used by the Tier B (web-search) discovery path: once a candidate product
URL is found, fetch it and pull a price. Prefers structured data (schema.org
JSON-LD, then standard price meta tags) over scraping visible text, because
structured prices are the actual product price while a bare "$" regex on
page text routinely grabs shipping thresholds, "compare at" values, or
unrelated numbers.

Security note: pages are untrusted input. BeautifulSoup is used with the
`lxml` *HTML* parser (not the XML parser), which does not resolve external
entities the way an XML parser would -- this avoids XXE on hostile pages.
No script content is ever executed; only static HTML is parsed.

Returns (price: float|None, method: str). Never raises.
"""
import json
import re

import requests
from bs4 import BeautifulSoup

from common import config

HEADERS = {
    **config.SHARED_HTTP_HEADERS,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
PRICE_RE = re.compile(r"\$\s?(\d{1,6}(?:,\d{3})*(?:\.\d{2})?)")
TIMEOUT = 5  # short: a product page that doesn't answer fast isn't worth waiting on in a batch
# The visible-text regex fallback is noisy -- it can grab "$1 shipping",
# placeholder "$1.00", or unrelated numbers. Structured methods (JSON-LD /
# meta / storefront selectors) are the real product price and accept any
# positive value; the regex fallback must clear a floor to be trusted, since
# a genuine medical device priced in cents/single dollars is vanishingly rare.
REGEX_MIN_PRICE = 10.0

# Pages we know won't yield a clean price via plain requests (heavy bot walls
# or login gates) -- skip fetching them entirely rather than burn a timeout.
SKIP_DOMAINS = (
    "amazon.", "ebay.", "walmart.", "facebook.", "pinterest.", "youtube.",
    "linkedin.", "instagram.", "alibaba.", "indiamart.",
)


def _clean_price(raw):
    if raw is None:
        return None
    try:
        val = float(str(raw).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None
    return val if 0 < val < 1_000_000 else None


def _from_jsonld(soup):
    """schema.org Product/Offer price -- the most reliable signal."""
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if not isinstance(item, dict):
                continue
            # Nested @graph
            if "@graph" in item and isinstance(item["@graph"], list):
                stack.extend(item["@graph"])
            offers = item.get("offers")
            for off in (offers if isinstance(offers, list) else [offers]):
                if isinstance(off, dict):
                    price = _clean_price(off.get("price") or off.get("lowPrice"))
                    if price is not None:
                        return price
    return None


def _from_meta(soup):
    """Standard price meta tags used by most storefront platforms."""
    selectors = [
        ("meta", {"property": "product:price:amount"}),
        ("meta", {"property": "og:price:amount"}),
        ("meta", {"itemprop": "price"}),
        ("meta", {"name": "twitter:data1"}),
    ]
    for tag, attrs in selectors:
        el = soup.find(tag, attrs=attrs)
        if el and el.get("content"):
            price = _clean_price(el["content"])
            if price is not None:
                return price
    # itemprop on a visible element (content attr or text)
    el = soup.find(attrs={"itemprop": "price"})
    if el:
        price = _clean_price(el.get("content") or el.get_text())
        if price is not None:
            return price
    return None


def _from_common_selectors(soup):
    """Well-defined storefront price containers (mainly WooCommerce, which
    powers a large share of small distributor/OEM sites)."""
    for sel in (".woocommerce-Price-amount", "p.price .amount", "span.price .amount"):
        el = soup.select_one(sel)
        if el:
            m = PRICE_RE.search(el.get_text(" ", strip=True))
            if m:
                price = _clean_price(m.group(1))
                if price is not None:
                    return price
    return None


def extract_price(url, session=None):
    """Fetch `url` and return (price, method). (None, reason) on miss/skip."""
    low = url.lower()
    if any(d in low for d in SKIP_DOMAINS):
        return None, "skip_domain"

    getter = session or requests
    try:
        resp = getter.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as e:
        return None, f"fetch_error:{type(e).__name__}"
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
        return None, f"status_{resp.status_code}"

    soup = BeautifulSoup(resp.text, "lxml")

    price = _from_jsonld(soup)
    if price is not None:
        return price, "jsonld"

    price = _from_meta(soup)
    if price is not None:
        return price, "meta"

    price = _from_common_selectors(soup)
    if price is not None:
        return price, "selector"

    # Last resort: first $ price in visible text (noisy -- lowest priority,
    # and must clear REGEX_MIN_PRICE to avoid "$1.00"-class garbage).
    m = PRICE_RE.search(soup.get_text(" ", strip=True))
    if m:
        price = _clean_price(m.group(1))
        if price is not None and price >= REGEX_MIN_PRICE:
            return price, "regex_text"

    return None, "no_price_found"


if __name__ == "__main__":
    for u in [
        "https://www.thuasneusa.com/product/stat-a-dyne-wrist-slider/",
        "https://www.graylinemedical.com/products/pedicraft-stay-safe-bed-stay-safe-bed-with-head-evaluation-76-x-45-x-38-34810",
    ]:
        print(extract_price(u), u)
