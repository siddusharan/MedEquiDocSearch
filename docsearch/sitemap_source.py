"""Resolve a confirmed manufacturer domain and inspect model-specific sitemap pages."""
import csv
import re
from urllib.parse import unquote, urlsplit

from matching import ROOT


def company_name(value):
    words = re.findall(r"[^\W_]+", value.casefold())
    while words and words[-1] in {"ag", "inc", "llc", "corp", "corporation", "ltd", "gmbh", "co"}:
        words.pop()
    return " ".join(words)


def manufacturer_domain(manufacturer):
    catalogue = ROOT / "data" / "oem_websites.csv"
    name = company_name(manufacturer)
    if not name or not catalogue.is_file():
        return None
    with catalogue.open(encoding="utf-8-sig", newline="") as stream:
        domains = {row["domain"].lower().removeprefix("www.") for row in csv.DictReader(stream)
                   if row["domain"] and company_name(row["oem_name"]) == name}
    if len(domains) == 1:
        domain = domains.pop()
        if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", domain):
            return domain
    return None


def sitemap_documents(manufacturer, model, model_match, session, domain=None):
    """Inspect model-specific sitemap pages of an OEM site.

    Args:
        manufacturer: manufacturer name used to look up a domain when none is given.
        model: model text (used for sitemap URL priority hints).
        model_match: regex that page paths/links must satisfy.
        session: budget-limited requests session.
        domain: confirmed OEM domain; overrides the name lookup.
    Returns:
        Up to 10 document dicts.
    """
    from images_documents.classification import classify_document
    from images_documents.discovery.oem_catalog_crawl import fetch_sitemap_urls
    from images_documents.discovery.product_page_documents import fetch_page_document_links

    domain = domain or manufacturer_domain(manufacturer)
    if not domain:
        return []
    hints = [re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")]
    urls = fetch_sitemap_urls(domain, session=session, max_urls=150, priority_hints=hints)
    matches = {}
    pages_fetched = 0
    for url in urls:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or (parsed.hostname or "").removeprefix("www.") != domain:
            continue
        if not model_match.search(unquote(parsed.path)):
            continue
        if parsed.path.lower().endswith(".pdf"):
            links = [(url, None)]
        elif pages_fetched < 2:
            pages_fetched += 1
            links = fetch_page_document_links(url, session=session) or []
        else:
            continue
        for href, title in links:
            path = unquote(urlsplit(href).path)
            if not model_match.search(f"{title or ''} {path}"):
                continue
            category = classify_document(url=href, title=title)
            matches[href] = {
                "url": href, "title": title or path.rsplit("/", 1)[-1],
                "category": category[0] if category else "Technical Document",
                "manufacturer": manufacturer, "confidence": "manufacturer site",
            }
    return list(matches.values())[:10]
