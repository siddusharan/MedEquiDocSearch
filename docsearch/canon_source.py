"""Find Canon Medical brochures on its public product pages.

Canon Medical has no public document search API. Its sitemap lists product
pages, and each page links to PDFs at ``/download/<type>-br-<product>`` (no
``.pdf`` suffix, so the generic sitemap stage misses them). These are
brochures; operator manuals are not published there.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urljoin, urlsplit

HOST = "us.medical.canon"
SITEMAP = f"https://{HOST}/sitemap.xml"
HEADERS = {"User-Agent": "DocSearch/1.0 (document links)"}
MAX_PAGES = 5


def is_canon(key):
    """True when a normalized manufacturer key is Canon (or former Toshiba) imaging."""
    return key == "canon" or key.startswith(("canonmedical", "toshibamedical"))


def canon_documents(manufacturer, model_match, session_factory):
    """Find brochures whose download name contains the model.

    Args:
        manufacturer: name shown on results.
        model_match: regex the product page path and download name must satisfy.
        session_factory: returns a new budget-limited session (one per thread).
    Returns:
        List of document dicts.
    Raises:
        requests.RequestException when the sitemap cannot be read.
    Side effects: one sitemap GET plus up to ``MAX_PAGES`` product page GETs.
    """
    response = session_factory().get(SITEMAP, headers=HEADERS)
    response.raise_for_status()
    pages = []
    for url in re.findall(r"<loc>\s*([^<\s]+)", response.text):
        parts = urlsplit(url)
        # /products/<category>/<product> only, not its sub-pages.
        segments = parts.path.strip("/").split("/")
        if (parts.hostname == HOST and len(segments) == 3 and segments[0] == "products"
                and model_match.search(segments[2])):
            pages.append(url)

    def links(page):
        reply = session_factory().get(page, headers=HEADERS)
        return re.findall(r'href="([^"]*/download/[^"]+)"', reply.text) if reply.ok else []

    results = {}
    pages = sorted(set(pages), key=len)[:MAX_PAGES]
    if not pages:
        return []
    with ThreadPoolExecutor(len(pages)) as pool:
        for page, found in zip(pages, pool.map(links, pages)):
            for href in found:
                url = urljoin(page, href)
                name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
                if urlsplit(url).hostname != HOST or not model_match.search(name):
                    continue
                title = re.sub(r"^[a-z]{2}-br-", "", name).replace("-", " ").title()
                results.setdefault(url, {
                    "url": url, "title": f"{title} brochure", "category": "Product Brochure",
                    "confidence": "manufacturer site", "manufacturer": manufacturer})
    return list(results.values())
