"""
Structured image extraction from a product page (Tier B, used when the
Shopify distributor federation's own image_url is empty or weak). Same
structured-first cascade shape as cost.extraction.price -- schema.org
JSON-LD first, then meta tags, then common CSS selectors -- since
structured data is the actual product image while scraping the first
<img> tag on a page routinely grabs a logo or nav icon instead.

No last-resort regex tier here (unlike price's visible-text `$` regex) --
there is no textual fallback for "guess an image," so this simply returns
None if the three structured tiers all miss. Missing is fine; wrong is not.

Security note: same as cost.extraction.price -- pages are untrusted input,
parsed via BeautifulSoup's lxml HTML parser (not XML), no script content
ever executed. This module also never downloads the *image itself* -- it
only extracts the URL string from the page; validating that URL (size/
content-type via a HEAD request) is a separate step in photo_pipeline.py.
"""
import json

import requests
from bs4 import BeautifulSoup

from common import config

HEADERS = {
    **config.SHARED_HTTP_HEADERS,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
TIMEOUT = 5


def _from_jsonld(soup):
    """schema.org Product "image" field -- the most reliable signal."""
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
            if "@graph" in item and isinstance(item["@graph"], list):
                stack.extend(item["@graph"])
            item_type = item.get("@type", "")
            types = item_type if isinstance(item_type, list) else [item_type]
            if "Product" not in types:
                continue
            image = item.get("image")
            if isinstance(image, list) and image:
                image = image[0]
            if isinstance(image, dict):
                image = image.get("url")
            if isinstance(image, str) and image.strip():
                return image.strip()
    return None


def _from_meta(soup):
    """og:image -- extremely common, high-precision "canonical photo for
    this page" signal, same idea as price's og:price:amount."""
    el = soup.find("meta", attrs={"property": "og:image"})
    if el and el.get("content"):
        return el["content"].strip()
    el = soup.find("meta", attrs={"name": "twitter:image"})
    if el and el.get("content"):
        return el["content"].strip()
    return None


def _from_common_selectors(soup):
    """Well-defined storefront product-image containers."""
    for sel in (".product-gallery img", ".product-image img", "#main-image",
                ".woocommerce-product-gallery__image img"):
        el = soup.select_one(sel)
        if el:
            src = el.get("src") or el.get("data-src")
            if src:
                return src.strip()
    return None


def extract_image(url, session=None):
    """Fetch `url` and return (image_url, method). (None, reason) on miss/skip."""
    getter = session or requests
    try:
        resp = getter.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as e:
        return None, f"fetch_error:{type(e).__name__}"
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
        return None, f"status_{resp.status_code}"

    soup = BeautifulSoup(resp.text, "lxml")

    image = _from_jsonld(soup)
    if image:
        return image, "jsonld"

    image = _from_meta(soup)
    if image:
        return image, "meta"

    image = _from_common_selectors(soup)
    if image:
        return image, "selector"

    return None, "no_image_found"
