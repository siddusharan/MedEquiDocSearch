"""Search published manuals by model without a vendor-specific adapter."""
import re
import unicodedata
from urllib.parse import quote

import requests

from matching import exact_phrase


def plain(value):
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def search_archive(manufacturer, model):
    from images_documents.classification import classify_document

    model_words = " ".join(re.findall(r"[^\W_]+", plain(model)))
    if not model_words:
        return []
    maker = re.sub(r"\s+(?:health\s*care|medical|corporation|inc|ltd)\.?$", "",
                   plain(manufacturer).strip(), flags=re.I)
    maker_words = " ".join(re.findall(r"[^\W_]+", maker))
    model_match = exact_phrase(model_words)
    maker_match = exact_phrase(maker_words) if maker_words else None
    collection = "manuals" if maker_words else "manuals_medicaldevices"
    query = (f'collection:{collection} AND mediatype:texts AND title:"{model_words}" '
             'AND (format:"Text PDF" OR format:"Image Container PDF") '
             'AND NOT access-restricted-item:true')
    if maker_words:
        query += f' AND (title:"{maker_words}" OR creator:"{maker_words}")'
    try:
        response = requests.get(
            "https://archive.org/advancedsearch.php",
            params={"q": query, "output": "json", "rows": 16,
                    "fl[]": ["identifier", "title", "creator"]}, timeout=3.5,
        )
        response.raise_for_status()
        rows = response.json().get("response", {}).get("docs", [])
    except (requests.RequestException, ValueError):
        return []

    documents = []
    for row in rows:
        title = row.get("title") or ""
        identifier = row.get("identifier") or ""
        if not identifier or not model_match.search(plain(title)):
            continue
        creator = row.get("creator") or ""
        if isinstance(creator, list):
            creator = " ".join(creator)
        if maker_match and not maker_match.search(plain(f"{title} {creator}")):
            continue
        category = classify_document(title=title)
        documents.append({
            "title": title, "url": "https://archive.org/details/" + quote(identifier, safe=""),
            "category": category[0] if category else "Technical Document",
            "manufacturer": manufacturer, "confidence": "Internet Archive · archived copy",
        })
    return sorted(documents, key=lambda doc: doc["category"] == "Technical Document")[:8]
