"""
General web-search document discovery for individual durable devices --
the same DuckDuckGo Lite pattern find_websites.py/rescout_durable_oems.py
already proved out for finding an OEM's *website*
(docs/HOW_TO_SCOUT_NEW_OEM_WEBSITES.md), applied one level down: search
for a real document (manual/IFU/datasheet/spec sheet) for one specific
device, by its own brand name + model/catalog number, instead of
searching for a company's homepage.

Kept in its own module rather than added to find_websites.py: that
module's docstrings, blocklist, and confidence scoring are all built
around "is this candidate the company's real homepage" -- a different
question with different signals (a document result is judged by whether
it actually LOOKS like a document, not by domain-name/company-name
token overlap) -- see CLAUDE.md's file-structure rule. Genuinely shared
plumbing (the DDG Lite redirect decoder, the live-browser Worker/session
lifecycle) is imported from find_websites.py, not duplicated.

Engine choice inherited unmodified from find_websites.py's own
2026-09-24 finding: lite.duckduckgo.com/lite/ is the only one of
Bing/Google/DDG-html/DDG-lite that didn't get blocked or rate-limited at
any real scale in this repo, with no proxy pool available to route
around a block. See search_company_ddg_lite's docstring for the full
write-up; not re-litigated here.
"""
import re
import urllib.parse

from find_websites import decode_ddg_lite_redirect

# Trademark/registration marks the GUDID brand-name field routinely
# carries verbatim ("MEDRAD® Intego...", "BD® Alaris™...") -- live-tested
# 2026-09-28: leaving the (r) in the query measurably hurt DDG Lite's
# result quality for "MEDRAD® Intego PET Infusion System" (0 documents
# found) vs. the same query with the symbol stripped (multiple real
# Bayer/Medrad brochures found in a manual check). Stripped before every
# query; never altered in any OUTPUT field (device_id/brand_name in the
# results row stay exactly as the source data has them).
_TRADEMARK_SYMBOLS_RE = re.compile("[®™©]")


def _strip_trademark_symbols(text):
    """Remove ®/™/© from a query string only -- see module-level comment
    above for why. Collapses the resulting double space (the symbol is
    usually glued to the preceding word with no space of its own)."""
    return re.sub(r"\s+", " ", _TRADEMARK_SYMBOLS_RE.sub("", text or "")).strip()

# A document-flavored query per device: the device's own brand name +
# catalog/model number, `filetype:pdf`. Live A/B tested 2026-09-28 on 10
# real durable devices against the original design (brand+model+"manual
# OR IFU OR \"instructions for use\" OR datasheet OR specifications", no
# filetype operator): that OR-boilerplate query consistently ranked
# generic OEM eIFU PORTAL homepages first (Edwards, Integra, Enovis --
# real pages, but the vendor's whole-catalog IFU lookup tool, not this
# specific device's document), landing 0/8 hits as device-specific in
# that test. Dropping the OR-boilerplate in favor of a bare
# `filetype:pdf` operator found genuine, correct manual/IFU PDFs for 9/10
# devices in the same test (BD Alaris, Sapphire kits, Infusomat, Plum 360,
# CADD, MEDRAD Intego all landed on real official or reseller-hosted
# manual PDFs) -- `filetype:pdf` was previously assumed empty/unreliable
# on DDG Lite based on an earlier, less rigorous spot-check; re-tested
# properly here and it works well for this query shape. The one failure
# ("Tetra Micro") is a brand-name-collision problem (generic word overlap
# with Motorola's TETRA radio line and an unrelated pet-food brand), not
# a query-design problem -- no query rewrite fixes a brand name that
# collides with unrelated products.
DOCUMENT_QUERY_SUFFIX = "filetype:pdf"


# Legal-entity suffixes dropped from a GUDID company name before it goes
# into a query ("AMERICAN DIAGNOSTIC CORP" -> "AMERICAN DIAGNOSTIC") --
# they add no search signal and only dilute DDG Lite's ranking.
_COMPANY_SUFFIX_WORDS = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "llc", "ltd",
    "limited", "gmbh", "ag", "ab", "sa", "spa", "srl", "bv", "nv", "kg", "plc",
    "lp", "llp", "de", "rl", "cv", "sas", "oy", "as", "kft", "pty",
}


def _company_query_words(company_name, brand_name):
    """The GUDID manufacturer's own name words to add to a device query,
    or "" when they'd add nothing: legal suffixes are dropped, and words
    already present in the brand name are skipped ("WELCH ALLYN, INC." adds
    nothing to brand "Welch Allyn, Inc."; "RASHMAN CORPORATION" adds
    "RASHMAN" to brand "Aneroids (82 etc.)"). Live-tested 2026-10-21:
    "American Diagnostic Corp Diagnostix 5413 ..." found ADC's own manuals,
    whereas the brand-only "Diagnostix 5413" returned National Instruments
    PXIe-5413 test-equipment PDFs."""
    brand_words = {w.lower() for w in re.findall(r"[A-Za-z0-9]+", brand_name or "")}
    # len > 1 also drops the fragments of a dotted suffix ("B.V." -> "B", "V").
    words = [w for w in re.findall(r"[A-Za-z0-9&]+", _strip_trademark_symbols(company_name))
             if len(w) > 1 and w.lower() not in _COMPANY_SUFFIX_WORDS and w.lower() not in brand_words]
    return " ".join(words)


def build_device_query(brand_name, model_number, catalog_number=None, device_category=None,
                       company_name=None):
    """The search string for one device. GUDID carries TWO distinct
    identifier fields per device -- "Model/version number" (model_number)
    and "Catalog number" (catalog_number) -- which are the same string on
    most rows but genuinely differ on some (e.g. a kit/family row has a
    catalog number but no separate model/version number, or vice versa).
    Earlier code only used one (catalog-preferred, falling back to
    model/version) -- this includes BOTH as separate query terms when
    they're both present and different, so a document keyed to whichever
    one the OEM actually put on its own page/filename still has a chance
    to match. Falls back to brand_name alone when neither identifier is
    on file -- a query with only `filetype:pdf` and no identifier at all
    would be too generic to be worth running, so the caller should skip a
    device with neither. Trademark symbols are stripped from the query
    text (see _strip_trademark_symbols) -- the raw brand_name/model_number/
    catalog_number strings themselves are untouched everywhere else
    (result rows, matching, output).

    2026-10-22: two optional disambiguators, both off when not passed (so
    the 2026-09-28 query shape is unchanged for callers that omit them):
      - company_name: the GUDID manufacturer name's words not already in
        the brand (see _company_query_words).
      - device_category: the device's GMDN category text, verbatim (e.g.
        "Transportable medical equipment stand"). Live-tested 2026-10-21:
        it moved Welch Allyn 901189 from generic catalog pages to real
        stand assembly instructions, and removed the NI PXIe-5413 noise
        from Diagnostix 5413.
    Query order: brand, company words, category, identifiers, filetype."""
    identifiers = [model_number]
    if catalog_number and catalog_number != model_number:
        identifiers.append(catalog_number)
    company_words = _company_query_words(company_name, brand_name) if company_name else ""
    parts = [_strip_trademark_symbols(p)
             for p in (brand_name, company_words, device_category, *identifiers) if p]
    return f'{" ".join(parts)} {DOCUMENT_QUERY_SUFFIX}'


def search_device_documents_ddg_lite(session, brand_name, model_number, catalog_number=None, max_results=10,
                                     device_category=None, company_name=None):
    """
    Runs one lite.duckduckgo.com/lite/ query for a single device's
    documents and returns [(url, title), ...] -- raw search hits, NOT
    yet filtered/classified (see classify_and_filter_hits). `session` is
    a live scrapling StealthySession, same object shape
    find_websites.search_company_ddg_lite expects (this function mirrors
    that one's fetch/parse shape exactly, just with a different query and
    no company-name/domain scoring, since a document result is judged on
    its own content signals, not on matching a company).
    device_category/company_name are passed through to build_device_query.
    """
    query = build_device_query(brand_name, model_number, catalog_number=catalog_number,
                               device_category=device_category, company_name=company_name)
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
    r = session.fetch(url, network_idle=True)
    results = r.css("a.result-link")
    hits = []
    for a in results[:max_results]:
        href = a.attrib.get("href", "")
        title = a.get_all_text()
        real_url = decode_ddg_lite_redirect(href)
        hits.append((real_url, title))
    return hits


def classify_and_filter_hits(hits, device_id, brand_name, model_number, catalog_number=None, device_category=None):
    """
    Runs images_documents.classification.classify_document over every raw
    search hit and keeps only the ones it recognizes as a real document
    category -- the same "never guess, drop what doesn't classify"
    convention every other document-discovery pass in this repo follows
    (discovery/document_crawl.py, discover_durable_oem_documents.py).

    Also tags each surviving hit with `match_confidence`, in three tiers.
    The base evidence is discovery.document_match's own exact-identifier-
    token logic (digit-bearing token shared between the device's own
    catalog/model number and the hit's URL/title) -- but a bare short
    numeric token turns out to collide across totally unrelated
    industries often enough that it can't be trusted alone (see below),
    so a shared token is further split into "corroborated" and
    "uncorroborated":

      "device_specific" -- a shared identifier token that is either (a)
        long/specific enough (>=6 alnum chars, via _is_distinctive_token)
        that a coincidental cross-industry collision is implausible, (b)
        corroborated by a real alpha-word overlap between the device's
        own brand name and the hit's URL/title (e.g. "genius" in both),
        (c) corroborated by the device's own letter+digit catalog code
        appearing as a literal compound substring in the hit (see
        _compound_identifier_match), or (d) corroborated by the device's
        own GMDN product-CATEGORY head noun (device_category, e.g.
        "thermometer") appearing in the hit -- real evidence caught live
        2026-09-28: Health Mart's real KD-2210 thermometer manual on
        grahamfield.com was titled "Model 2210 Digital Thermometer
        Instructions for Use" -- no brand-word or compound-code overlap
        with "Health Mart" at all (a retailer private-label name never
        printed on the real manual), but the doc's own text plainly
        confirms it's the same PRODUCT TYPE ("thermometer") as the
        device's own GMDN category ("Intermittent electronic patient
        thermometer") -- exactly the signal that also tells apart a real
        thermometer from the *product-line-name* collisions brand/token
        matching alone can't ("Genius 2" thermometer vs. "Genius 2"
        battery charger; device_category would say "thermometer" isn't
        anywhere in a battery-charger page).
      "unverified_collision_risk" -- a shared identifier token exists,
        but it's ONLY a short bare number/code with no brand-word
        corroboration at all -- live-caught 2026-09-28 testing 30 real
        durable devices: "PUBLIX" (catalog 84-329) matched a BEGA
        (outdoor LIGHTING fixtures) install guide on the digit string
        "84329" alone; "Health Mart" (KD-2210) matched three Kohler
        (PLUMBING fixtures) spec sheets on "2210"; "Plum" (1968528)
        matched a Ferguson (plumbing supplier) installation PDF; "Actherm"
        (3230+Ex) matched an Olimex industrial temperature-controller
        manual on "3230". None of these share ANY brand/product word with
        the device -- purely a coincidental short numeric code, the exact
        failure mode this tier exists to isolate from a trustworthy hit.
        KNOWN RESIDUAL GAP this doesn't catch: two entirely different
        real products sharing the same literal consumer brand name (e.g.
        Cardinal Health's "Genius 2" tympanic thermometer vs. NOCO's
        "Genius 2" battery charger) -- a brand-word overlap check can't
        tell those apart since the collision IS the brand name itself,
        not just a coincidental digit; only the OEM's own company name
        appearing in the hit (which many legitimate third-party reseller/
        manual-archive pages never mention) could, and requiring that
        would create false negatives on real hits hosted off-domain. Not
        solved here -- flagged as a known limit, not silently ignored.
      "generic_portal" -- classifies as a real document category, but no
        identifier overlap at all -- caught live 2026-09-28 on this exact
        query shape: "Tetra Micro" + "FP-0010214" + "IFU" surfaced
        https://eifu.edwards.com/eifu/ and
        https://labeling.integralife.com/eifu/pages/eifu-home, both real
        eIFU PORTAL homepages an OEM points every one of its devices to,
        not evidence this specific device's IFU lives there.

    None of the three tiers are ever dropped -- every tier is still a
    legitimate lead a human could follow -- but only "device_specific" is
    fit to feed match_devices_against_documents-style automated coverage
    counting; "unverified_collision_risk" needs a human glance before
    being trusted, same spirit as the rest of this project's fail-open
    convention (verify_candidates.py's `review` tier).

    Returns a list of dicts ready to write to a results row:
    {"device_id", "url", "title", "document_category", "match_confidence"}.

    Imported lazily (not at module top) so this module stays importable
    from inside the .venv-only browser worker process without also
    requiring the separate images_documents package's own dependencies
    at import time for callers that only need build_device_query/
    search_device_documents_ddg_lite (e.g. a lightweight accuracy check).
    """
    import sys
    from pathlib import Path

    # Both images_documents/ and common/ are "double-nested" in this repo
    # (the real package lives at <dir>/<dir>/..., e.g.
    # images_documents/images_documents/classification.py and
    # common/common/text_match.py) -- each needs its OWN outer directory
    # on sys.path, not the shared repo root.
    repo_images_documents = Path(__file__).resolve().parent.parent
    repo_root = repo_images_documents.parent
    repo_common = repo_root / "common"
    for p in (str(repo_images_documents), str(repo_common)):
        if p not in sys.path:
            sys.path.insert(0, p)
    from images_documents.classification import classify_document
    from images_documents.discovery.document_match import (
        _alpha_tokens, _has_only_generic_overlap, _identifier_tokens,
    )

    def _is_distinctive_token(t):
        """True when a shared identifier token is long/specific enough
        (>=6 alnum chars) that a coincidental cross-industry collision is
        implausible -- e.g. "8015bdddxen1250" or "17000028"; a bare
        4-5-char code like "3230" or "2210" is common enough across
        unrelated part-numbering schemes that length alone can't be
        trusted (see the module docstring's real collisions)."""
        return len(t) >= 6

    def _normalize_compound(text):
        """Lowercase, alnum-only squash of a string -- "KD-2210" and
        "K-2210" become "kd2210" and "k2210" respectively, i.e. DIFFERENT
        strings, unlike _identifier_tokens (imported above) which SPLITS
        on the hyphen and would reduce both to the same bare "2210" token.
        That token-splitting is exactly why "KD-2210" false-collided with
        Kohler's unrelated "K-2210" in the 2026-09-28 test batch -- the
        letter prefix that would have told them apart was discarded as a
        separate token instead of kept attached to its digits."""
        return re.sub(r"[^a-z0-9]", "", (text or "").lower())

    def _compound_identifier_match(identifier, doc_text):
        """True when `identifier` (e.g. a catalog number like "KD-1830")
        contains BOTH a letter and a digit and its normalized (alnum-only)
        form appears as a literal substring of doc_text's own normalized
        form. A letter+digit compound preserves the OEM's specific
        catalog-code shape -- far less likely to coincidentally collide
        than the bare digit-only token _identifier_tokens extracts alone
        -- so this alone is enough to call a hit device_specific even
        with no brand-word corroboration (fixes the false-negative this
        module's earlier version had on CVS/Pharmacy's real "KD-1830"
        match and Health Mart's real "KD-2210" match, both retailer
        private-label brands that never appear in a third-party manual's
        own text, so brand-word corroboration alone couldn't save them).
        A pure-digit identifier (no letters at all, e.g. "1968528") gets
        no benefit here -- it offers no more specificity than the plain
        token check already provides, and is exactly the shape that
        genuinely does collide across industries (see PUBLIX/BEGA,
        Plum/Ferguson in the module docstring)."""
        norm_id = _normalize_compound(identifier)
        if len(norm_id) < 4 or not (any(c.isalpha() for c in norm_id) and any(c.isdigit() for c in norm_id)):
            return False
        return norm_id in _normalize_compound(doc_text)

    def _category_head_noun(category_text):
        """The category's head noun -- its last alpha token >=4 chars
        (e.g. "Intermittent electronic patient thermometer" -> "thermometer")
        -- used as the single corroborating product-type word rather than
        every word in the category string. The head noun is what actually
        names the kind of thing being searched for; the modifier words
        before it ("intermittent", "electronic", "patient") are too
        generic/broad across unrelated GMDN categories to trust as
        corroboration on their own (unlike a genuinely distinctive brand
        word, a generic adjective repeats across hundreds of categories).
        Returns None when the category string has no alpha token >=4
        chars (e.g. missing/blank category -- the caller then simply
        skips this corroboration path, same as omitting brand_name)."""
        tokens = re.findall(r"[a-z]+", (category_text or "").lower())
        candidates = [t for t in tokens if len(t) >= 4]
        return candidates[-1] if candidates else None

    device_tokens = (_identifier_tokens(model_number) | _identifier_tokens(brand_name)
                      | _identifier_tokens(catalog_number or ""))
    brand_alpha_tokens = _alpha_tokens(brand_name)
    category_noun = _category_head_noun(device_category)

    out = []
    for url, title in hits:
        result = classify_document(url=url, title=title)
        if result is None:
            continue
        category, _method, _reasons = result

        doc_tokens = _identifier_tokens(url) | _identifier_tokens(title)
        shared = device_tokens & doc_tokens
        shared = shared if not _has_only_generic_overlap(shared) else set()

        if not shared:
            confidence = "generic_portal"
        else:
            doc_text = f"{url} {title or ''}"
            doc_alpha_tokens = _alpha_tokens(url) | _alpha_tokens(title)
            brand_corroborated = bool(brand_alpha_tokens & doc_alpha_tokens)
            compound_corroborated = (
                _compound_identifier_match(model_number, doc_text)
                or _compound_identifier_match(catalog_number or "", doc_text)
            )
            category_corroborated = bool(category_noun) and category_noun in doc_alpha_tokens
            if (brand_corroborated or compound_corroborated or category_corroborated
                    or any(_is_distinctive_token(t) for t in shared)):
                confidence = "device_specific"
            else:
                confidence = "unverified_collision_risk"

        out.append({
            "device_id": device_id, "url": url, "title": title,
            "document_category": category, "match_confidence": confidence,
        })
    return out
