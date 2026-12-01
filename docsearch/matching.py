"""Shared paths, text matching and ranking helpers for MedEquiDocSearch.

Importing this module also puts the bundled libraries under ``lib/`` on
``sys.path`` (``common``, ``cost``, ``images_documents`` and the
``oem_domain`` search helpers), so every other ``docsearch`` module can import
them without installing anything extra.
"""
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "lib"
DATA = ROOT / "data"

for _path in ("images_documents/oem_domain", "images_documents", "cost", "common"):
    _full = str(LIB / _path)
    if _full not in sys.path:
        sys.path.insert(0, _full)


def exact_phrase(value):
    """Compile a regex matching the letters/digits of ``value`` as one phrase.

    Punctuation and spacing between tokens are ignored, so ``WS-960P``,
    ``WS 960P`` and ``ws960p`` all match.

    Args:
        value: model or manufacturer text.
    Returns:
        A case-insensitive compiled pattern with word boundaries.
    Raises:
        ValueError: when ``value`` has no letters or digits.
    """
    parts = re.findall(r"[^\W_]+", value, re.UNICODE)
    if not parts:
        raise ValueError("Use a manufacturer or model containing letters or numbers")
    return re.compile(r"(?<!\w)" + r"[\W_]*".join(map(re.escape, parts)) + r"(?!\w)", re.I)


def rank_manual(label):
    """Rank a document label: 0 planning/pre-installation, 1 installation/service, 2 other.

    Args:
        label: category plus title text.
    Returns:
        An int; lower sorts first.
    """
    if re.search(r"pre.?installation|site (?:planning|preparation)|building planning", label, re.I):
        return 0
    if re.search(r"installation|service manual|technical data", label, re.I):
        return 1
    return 2


def web_search_links(manufacturer, model):
    """Build Google search shortcuts shown under the results.

    Args:
        manufacturer: may be empty.
        model: model text.
    Returns:
        List of ``{"label", "url"}`` dicts.
    """
    fallback = []
    for term in ("pre-installation manual", "site planning guide"):
        query = f'"{model}" "{term}"'
        if manufacturer:
            query = f'"{manufacturer}" {query}'
        fallback.append({"label": term, "url": "https://www.google.com/search?" + urlencode({"q": query})})
    return fallback
