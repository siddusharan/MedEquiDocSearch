"""Search manufacturer websites through WordPress's public media API.

``data/wordpress_apis.csv`` (built by ``scripts/scan_wordpress_apis.py``) maps a
manufacturer domain to its ``/wp-json/wp/v2/media`` endpoint. One query per
search term returns uploaded documents with title and file URL as JSON, with no
login, key or browser.
"""
import csv
import html
import re
from functools import lru_cache
from urllib.parse import unquote, urlsplit

from matching import DATA

WORDPRESS_CSV = DATA / "wordpress_apis.csv"
DOCUMENT_SUFFIXES = (".pdf", ".doc", ".docx", ".zip")
MAX_DOCUMENTS = 20


@lru_cache(maxsize=1)
def wordpress_apis():
    """Return ``{domain: media_url}`` from the CSV (empty when it is missing). Cached."""
    if not WORDPRESS_CSV.is_file():
        return {}
    with WORDPRESS_CSV.open(encoding="utf-8", newline="") as stream:
        return {row["domain"]: row["media_url"] for row in csv.DictReader(stream)}


def wordpress_documents(media_url, manufacturer, model, model_match, session):
    """Find documents naming the model in one site's WordPress media library.

    Args:
        media_url: the site's ``/wp-json/wp/v2/media`` endpoint.
        manufacturer: name shown on results.
        model: model text; punctuation is replaced by spaces for the query.
        model_match: regex the title or file name must satisfy.
        session: budget-limited requests session.
    Returns:
        Up to ``MAX_DOCUMENTS`` document dicts.
    Raises:
        requests.RequestException or ValueError when the site fails, so the stage
        is reported as an error instead of as "no documents".
    Side effects: one HTTP GET, or two when the model contains punctuation.
    """
    from images_documents.classification import classify_document

    spaced = " ".join(re.findall(r"[^\W_]+", model, re.UNICODE))
    results = {}
    for term in dict.fromkeys((model, spaced)):
        response = session.get(media_url, headers={"User-Agent": "DocSearch/1.0 (document links)"}, params={
            "search": term, "media_type": "application", "per_page": 50,
            "_fields": "id,title,source_url"})
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("unexpected WordPress response")
        for row in rows:
            url = row.get("source_url") or ""
            path = unquote(urlsplit(url).path)
            if urlsplit(url).scheme not in ("http", "https") or not path.lower().endswith(DOCUMENT_SUFFIXES):
                continue
            title = html.unescape((row.get("title") or {}).get("rendered") or "").strip()
            name = path.rsplit("/", 1)[-1]
            if not model_match.search(title) and not model_match.search(name.replace("_", " ")):
                continue
            category = classify_document(url=url, title=title)
            results.setdefault(url, {
                "url": url, "title": title or name,
                "category": category[0] if category else "Technical Document",
                "confidence": "manufacturer site", "manufacturer": manufacturer,
            })
        if results:
            break
    return list(results.values())[:MAX_DOCUMENTS]
