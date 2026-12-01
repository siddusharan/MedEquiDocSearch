"""
openFDA device-registration query core -- shared by every tool that needs to
look a company up in FDA's public device registration/listing database
(https://api.fda.gov/device/registrationlisting.json), free/keyless (with a
much lower rate limit) or keyed via OPENFDA_API_KEY (240 req/min, 120k/day;
see https://open.fda.gov/apis/authentication/).

Extracted 2026-09-03 from address/address/discovery/openfda.py -- the
querying, name-normalization/scoring, and best-registration-selection logic
here has nothing to do with contact-lookup specifically (that stays in
address/, see _pick_address/_pick_phone/_pick_email/lookup_fda_contact
there) and is exactly what oem_families/ also needs for FDA
owner_operator-based family linking (lookup_fda_owner_operator, added
Phase 4) -- one real home for this logic instead of two copies.

Name validation is the whole safety story here, same principle as
common.discovery.oem_domain.domain_matches_oem: a registration record
attributed to the wrong company is worse than no record at all. Every hit
is scored against the queried name (legal-suffix-stripped, fuzzy-matched)
-- callers decide what to do with a low score; this module never guesses on
its own.
"""
import re
import unicodedata

import requests
from rapidfuzz import fuzz

from . import config
from .throttle import Throttle

BASE_URL = "https://api.fda.gov/device/registrationlisting.json"
TIMEOUT = 10
NAME_MATCH_THRESHOLD = 0.85

# Legal-entity suffixes carry no identity signal when comparing two company
# names -- "Stille AB" vs "STILLE AKTIEBOLAG" should score on "stille" alone.
# Deliberately conservative (extend rather than loosen): a false suffix strip
# that accidentally eats a real identity token would let two different
# companies' names collapse to the same string.
_LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "co", "company",
    "corp", "corporation", "gmbh", "ag", "ab", "as", "a-s", "sa", "srl",
    "bv", "oy", "oyj", "kk", "plc", "kg", "nv", "spa", "aps", "pty",
    "pte", "sdn", "bhd", "group", "holdings", "international", "intl",
}

_session = requests.Session()
_session.headers.update(config.SHARED_HTTP_HEADERS)
MIN_INTERVAL = 0.3  # ~200/min, comfortably under the 240/min keyed limit
_throttle = Throttle(MIN_INTERVAL)


def _strip_diacritics(text):
    """
    Strip combining diacritical marks (e.g. "Jörg" -> "Jorg") before a name
    goes into an openFDA search query. Confirmed live 2026-09-03: openFDA's
    registrationlisting search returns HTTP 400 BAD_REQUEST for a search
    phrase containing ANY non-ASCII/accented character -- not a rate limit
    or a transient failure, the identical query fails every single time
    ("Jörg Sohn GmbH" -> 400; "Jorg Sohn GmbH", accent-stripped, -> 200
    with real results). Retrying an accented name against the raw API is
    therefore pointless -- this transport-level workaround is what makes
    international OEM names queryable at all.

    This is query-transport only, not an identity change: _normalize_name/
    _name_score (used to SCORE a returned hit against the original,
    still-accented oem_name) are untouched by this function and still
    tokenize on [a-z0-9] only, so a company name with a diacritic can still
    score lower than its accent-free equivalent would -- a separate,
    pre-existing characteristic of the scoring step, not something this
    fix addresses.
    """
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(c for c in normalized if not unicodedata.combining(c))


def _normalize_name(name):
    tokens = re.findall(r"[a-z0-9]+", (name or "").lower())
    tokens = [t for t in tokens if t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


def _name_score(a, b):
    """(score 0..1, exact) comparing two company names, suffix-stripped."""
    na, nb = _normalize_name(a), _normalize_name(b)
    if not na or not nb:
        return 0.0, False
    if na == nb:
        return 1.0, True
    return fuzz.token_sort_ratio(na, nb) / 100.0, False


def _raw_search(field, value, session=None):
    """
    One paced query against registrationlisting.json. Returns a list of
    result dicts on success (possibly empty -- openFDA returns HTTP 404
    with a {"error": {"code": "NOT_FOUND"}} body for a genuine zero-result
    query, confirmed live 2026-09-03, which is NOT a failure), or None if
    the request itself failed (network error, timeout, a non-200/404
    status such as 429/5xx, or an unparseable body) -- never raises.

    This None-vs-[] distinction is what lets lookup_fda_owner_operator tell
    "genuinely no match" apart from "couldn't find out" -- see its
    docstring for why collapsing them is unsafe for a caller that caches
    results. _search (below) collapses both back to [] for
    lookup_fda_contact, which never needed the distinction.
    """
    _throttle.wait()
    getter = session or _session
    params = {"search": f'{field}:"{_strip_diacritics(value)}"', "limit": 10}
    if config.OPENFDA_API_KEY:
        params["api_key"] = config.OPENFDA_API_KEY
    try:
        resp = getter.get(BASE_URL, params=params, timeout=TIMEOUT)
    except requests.RequestException:
        return None
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    return data.get("results") or []


def _search(field, value, session=None):
    """One paced query against registrationlisting.json. Returns a list of
    result dicts, or [] on no-match/error -- never raises."""
    results = _raw_search(field, value, session=session)
    return results if results is not None else []


def _best_registration(oem_name, hits):
    """
    Dedupe hits by registration_number (the API returns one row per product,
    so the same establishment repeats many times), score each unique
    registration's name against oem_name -- checking both the registrant
    name and the owner/operator firm name, since they occasionally differ
    -- and return (registration_dict, score, exact) for the best match, or
    (None, 0.0, False) if there's nothing to score.
    """
    by_regnum = {}
    for hit in hits:
        reg = hit.get("registration") or {}
        regnum = reg.get("registration_number")
        if regnum and regnum not in by_regnum:
            by_regnum[regnum] = reg

    best, best_score, best_exact = None, 0.0, False
    for reg in by_regnum.values():
        score, exact = _name_score(oem_name, reg.get("name"))
        oo_score, oo_exact = _name_score(oem_name, (reg.get("owner_operator") or {}).get("firm_name"))
        if oo_score > score:
            score, exact = oo_score, oo_exact
        if score > best_score:
            best, best_score, best_exact = reg, score, exact
    return best, best_score, best_exact


def lookup_fda_owner_operator(oem_name, session=None):
    """
    FDA owner/operator lookup via registrationlisting.json -- returns FDA's
    own canonical parent-company id for a company name, for use as a
    family-linking signal (see oem_families/). Queries the registrant/
    company name fields (registration.name -> registration.owner_operator.
    firm_name fallback, same order as lookup_fda_contact) -- deliberately
    NOT proprietary_name (the product name field), which produces false
    positives on product names that happen to share a word with an
    unrelated OEM: confirmed live 2026-09-03, searching "Rigel" by
    proprietary_name surfaced an unrelated spine-implant company's product
    literally named "RIGEL 3DR Cervical Interbody System", nothing to do
    with Rigel Medical.

    Returns a dict, always with a "status" key:

      status == "match": a candidate was found (from either search).
        Also carries owner_operator_number (str -- leading zeros matter,
        never cast to int), owner_operator_name, registration_number,
        score (0..1), and exact (bool). The score is returned AS-IS, not
        gated against any threshold -- unlike lookup_fda_contact, this
        function never decides acceptance itself. The caller (oem_families'
        union-find) applies its own threshold, and a stricter one at that:
        a bad contact-lookup match costs one wrong address row, but a bad
        family-link match merges two entire OEM families and, via website
        propagation, corrupts every member of both (see the living status
        doc for the 0.85-vs-0.92 threshold decision).

      status == "no_match": both searches (registration.name and
        registration.owner_operator.firm_name) genuinely returned zero
        hits -- nothing to score at all, not just a low score. This is
        openFDA's normal response shape for "no such company": it returns
        HTTP 404 for a zero-result query (confirmed live), which
        _raw_search already treats as a valid empty result, not a failure.

      status == "request_failed": a network/HTTP/parse failure prevented
        even knowing whether a match exists. A caller that caches results
        (oem_families/fda_lookup.py, Phase 5) MUST NOT cache this the same
        way as "no_match" -- caching a transient failure as "no match"
        would wrongly and permanently mark a genuinely FDA-registered OEM
        as unmatched.

    Never raises.
    """
    if not oem_name or not oem_name.strip():
        return {"status": "no_match"}

    hits = _raw_search("registration.name", oem_name, session=session)
    if hits is None:
        return {"status": "request_failed"}
    if not hits:
        hits = _raw_search("registration.owner_operator.firm_name", oem_name, session=session)
        if hits is None:
            return {"status": "request_failed"}
    if not hits:
        return {"status": "no_match"}

    reg, score, exact = _best_registration(oem_name, hits)
    if not reg:
        return {"status": "no_match"}

    owner_operator = reg.get("owner_operator") or {}
    return {
        "status": "match",
        "owner_operator_number": owner_operator.get("owner_operator_number"),
        "owner_operator_name": owner_operator.get("firm_name"),
        "registration_number": reg.get("registration_number"),
        "score": score,
        "exact": exact,
    }
