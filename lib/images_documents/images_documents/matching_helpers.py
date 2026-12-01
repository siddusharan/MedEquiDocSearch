"""
Shared string-matching primitives for Tier 2 OemCrawlProfile modules
(profiles/dentium.py, ki_mobility.py, creo_medical.py, grason_stadler.py,
midmark.py, qiagen.py, corin.py, alimed.py). These four functions were
independently copy-pasted byte-for-byte (or near-identical) into each of
those profile files -- several of their own docstrings already say "same
reasoning as X.py's _confidence_for"/"same shape as grason_stadler.py" --
so this module is that already-acknowledged shared logic, finally
factored out per CLAUDE.md's >3-files-duplicated rule instead of staying
copy-pasted.

What deliberately stays local to each profile, NOT here: `GENERIC_TOKENS`
(vendor-specific stoplist), the match-field name, the minimum
substring/token-overlap length thresholds a given profile chooses to
require, and any special-cased term (e.g. creo_medical.py's own-company-
name check) -- those encode real, per-vendor matching decisions, not
duplicated boilerplate.
"""
import re


def normalize(s):
    """Lowercase, alnum-only normalization -- e.g. for exact-substring
    matching between a device's model_number/model_name and a candidate
    document's title."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def tokenize(s, min_len=3):
    """Lowercase word tokens of at least `min_len` characters -- for the
    token-overlap fallback pass most profiles run after a substring match
    fails. Most profiles use the default of 3; ki_mobility.py uses 2
    (its Axiom variant codes are shorter)."""
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) >= min_len}


def candidate_terms(model_number, model_name):
    """The non-empty, stripped subset of (model_number, model_name) to
    try as match terms, in that order."""
    terms = []
    for t in (model_number, model_name):
        if t and t.strip():
            terms.append(t.strip())
    return terms


def confidence_for(term):
    """"high" only for a genuinely long/specific matched term (>=8
    normalized chars) or one carrying a digit; a short bare word is
    "medium" -- the shared scoring reasoning dentium.py/creo_medical.py/
    ki_mobility.py's own docstrings already pointed at each other for.
    Callers with an extra vendor-specific special case (e.g.
    creo_medical.py's own-company-name check) should check that first and
    only fall back to this for the general case."""
    norm = normalize(term.replace("token:", "", 1) if term.startswith("token:") else term)
    if not norm:
        return "medium"
    if len(norm) >= 8:
        return "high"
    if any(ch.isdigit() for ch in norm) and len(norm) >= 4:
        return "high"
    return "medium"
