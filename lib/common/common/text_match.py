"""
Pure string-normalization primitives shared by every fuzzy-match consumer
(cost/matching/scoring.py's device-price matching, address/'s OEM-name
matching in discovery/oem_domain.py and discovery/openfda.py, and
images_documents/'s device-confirmation matching). No domain-specific
scoring logic lives here -- only text normalization with no I/O, so it's
trivially unit-testable in isolation.
"""
import re

TRADEMARK_RE = re.compile(r"[®™*]")
PUNCT_RE = re.compile(r"[^\w\s]")
ALNUM_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")


def normalize_text(text):
    """Strip trademark symbols that break token matching (e.g. 'TruZone®' vs 'TruZone')."""
    return TRADEMARK_RE.sub("", text or "").strip()


def normalize_for_fuzzy(text):
    """Lowercase and drop punctuation so 'Stat-A-Dyne' == 'Stat A Dyne' etc."""
    text = normalize_text(text).lower()
    return PUNCT_RE.sub(" ", text)


def alnum_tokens(text):
    return set(ALNUM_TOKEN_RE.findall((text or "").lower()))
