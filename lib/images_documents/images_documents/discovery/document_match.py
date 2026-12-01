"""
Device-level identifier-only matching for Phase 2 document discovery (see
docs/superpowers/specs/2026-07-29-phase2-document-discovery-design.md,
resolved open question 2). No fuzzy scoring -- cost.matching.scoring.
score_match's fuzzy path is what caused Phase 1's real false positives
(generic-word category relaxation, OEM-domain-match alone), and generic
corporate terms ("certificate", "manual", "compliance") make text-document
matching more false-positive-prone than image matching, not less. A
document only stages against a device when a real identifier -- an
alphanumeric token containing at least one digit, e.g. a model/part number
-- appears verbatim in both the device's model_name/model_number and the
document's url/title. A digit-bearing token alone isn't always real
identity evidence, though: GENERIC_MEASUREMENT_STOPWORDS + the "sole
overlap" guard below refine this for generic measurement-type words
(e.g. "spo2", "co2") that end in a digit but name a category, not a
specific device -- see _has_only_generic_overlap. Pure function, no I/O,
so every routing rule is unit-testable without a DB.

2026-09-18 additions ("Bucket C", see docs/2026-09-08-oem-document-
pipeline-status.md): the exact-identifier pass above never matches a real
document named by *product family* rather than by SKU (e.g. Kulzer's
`pala-mill-and-cast.pdf` vs. a device's own catalog SKU `66030384`,
confirmed live). Two changes, both additive/opt-in so every existing
caller and the exact-match tests above stay byte-identical:

1. `_family_tokens` / the family-fallback pass in
   `match_devices_against_documents` -- tried only when the exact pass
   found zero matches for a document, and only when the caller opts in by
   passing `oem_name` (default None = the fallback never fires, matching
   every pre-2026-09-18 call site exactly). Deliberately narrow, not a
   generalized fuzzy matcher (see `_family_tokens`'s own docstring for why
   the OEM's own name and a generic-device-word stopword list are both
   excluded from candidate tokens -- both are real false-positive shapes
   found while building this).
2. A DEVICE_ONLY_CATEGORIES document that still matches zero devices after
   both passes is no longer silently dropped -- it now falls through to
   OEM-level staging as `document_category='Unmatched Reference'` (a link,
   not a device-specific match) instead of being left cached-only. This is
   the direct fix for "if a real document can't be tied to one device, at
   least surface it as a link" -- see `common/sql/023_...` for the CHECK
   constraint widening this required.
"""
import re

from common.text_match import alnum_tokens

# 7 categories that are always device-specific by nature (a User Manual for
# Model X is never shared with Model Y) -- a document here with no
# identifier hit on any device under its OEM is now staged at the OEM
# level as document_category='Unmatched Reference' (2026-09-18 -- see
# module docstring) rather than left cached-only.
DEVICE_ONLY_CATEGORIES = frozenset({
    "User Manual", "IFU", "Wiring Diagram", "Service Manual",
    "Installation Guide", "Specification Sheet", "Preventive Maintenance Checklist",
})

# Calibration Certificate is sometimes per-device (a cal cert for a specific
# serialized instrument) and sometimes OEM-wide (a blanket cert covering a
# whole product line) -- try device-level identifier matching first, same as
# DEVICE_ONLY_CATEGORIES, but fall back to the OEM-level track instead of
# being dropped when no device identifier hits.
DEVICE_WITH_OEM_FALLBACK_CATEGORIES = frozenset({"Calibration Certificate"})

# Compliance Certificate and Warranty Document are OEM-wide by nature (see
# design doc "Conclusion this design is built on") -- forcing them through
# device-level identifier matching would be a structural mismatch, not a
# precision problem, so they go straight to the OEM-level track.
OEM_ONLY_CATEGORIES = frozenset({"Compliance Certificate", "Warranty Document"})


def _identifier_tokens(text):
    """Alphanumeric tokens (>=3 chars, common.text_match.alnum_tokens'
    floor) that contain at least one digit -- a real model/part-number
    signal, not a generic word. Restricting to digit-bearing tokens is what
    keeps this an *identifier* match rather than a bag-of-words overlap:
    without it, a device named "... System" and a document titled
    "... System Manual" would collide on the word "system" alone, exactly
    the kind of generic-word false positive Phase 1's score_match needed
    several hard caps to suppress (see cost/matching/scoring.py
    GENERIC_PART_STOPWORDS). The digit-bearing check alone is not
    sufficient, though -- see GENERIC_MEASUREMENT_STOPWORDS and
    _has_only_generic_overlap below for the refinement caught live."""
    return {t for t in alnum_tokens(text) if any(ch.isdigit() for ch in t)}


# Generic measurement-type/spec-attribute words that happen to end in a
# digit and would otherwise pass _identifier_tokens' digit-bearing check --
# real false positive found live: a Philips IFU titled "...Measurements
# SpO2, NBP, CL Resp. POD..." matched 36 unrelated devices (SpO2 sensors,
# gas modules, fetal belts, ECG adapters) on "spo2" alone. Same "a
# coincidental shared word is not real identity evidence" principle as
# cost/matching/scoring.py's GENERIC_PART_STOPWORDS, for this matcher's
# own false-positive shape (a generic clinical/measurement term ending in
# a digit) rather than that one's (a generic mechanical part noun).
GENERIC_MEASUREMENT_STOPWORDS = {"spo2", "co2", "16ch"}


def _is_zero_padding_token(t):
    """True for a token that's ALL zero digits ("000", "0000", ...) -- a
    placeholder/padding segment in a part-number scheme, not an identifier.
    Real false positive found live 2026-09-11: a Medtronic IFU
    (".../PT00136673A00_IFU_301-000-000.pdf") matched 18 unrelated Stryker
    devices purely because their part numbers all end "-000-000" (Stryker's
    own default-variant suffix convention) -- the same "coincidental shared
    token is not identity evidence" failure as GENERIC_MEASUREMENT_STOPWORDS,
    just numeric instead of a word. Digits-only "100", "301" etc. are NOT
    covered -- those vary enough to still be real signal; only a token with
    no non-zero digit at all carries zero identifying information."""
    return t.isdigit() and set(t) == {"0"}


def _has_only_generic_overlap(shared_tokens):
    """
    True when the entire shared-token evidence for a match is generic
    measurement-type words / all-zero padding tokens and nothing else --
    same "sole overlap" guard as cost/matching/scoring.py's
    _has_only_generic_overlap, applied to this matcher's own generic-token
    shapes. A real identifier alongside a generic token (e.g. both "spo2"
    AND a real model number overlap) is untouched by this guard; it only
    fires when the generic token(s) are the *sole* evidence.
    """
    return bool(shared_tokens) and all(
        t in GENERIC_MEASUREMENT_STOPWORDS or _is_zero_padding_token(t) for t in shared_tokens
    )


# Common device-category/hardware nouns excluded from _family_tokens'
# candidate set -- a family "identifier" built from these carries no real
# discriminating signal (every device in a whole product line, or a whole
# OEM's catalog, plausibly shares words like "system"/"kit"/"probe"), the
# same "a coincidental shared word is not identity evidence" principle as
# GENERIC_MEASUREMENT_STOPWORDS above and cost/matching/scoring.py's
# GENERIC_PART_STOPWORDS.
_GENERIC_FAMILY_STOPWORDS = frozenset({
    "system", "systems", "device", "devices", "monitor", "monitors",
    "module", "modules", "sensor", "sensors", "unit", "units", "kit",
    "kits", "set", "sets", "guide", "guides", "instrument", "instruments",
    "tool", "tools", "holder", "holders", "clip", "clips", "tube", "tubes",
    "valve", "valves", "filter", "filters", "electrode", "electrodes",
    "plate", "plates", "screw", "screws", "drill", "drills", "blade",
    "blades", "needle", "needles", "syringe", "syringes", "tray", "trays",
    "stand", "stands", "mount", "mounts", "bracket", "brackets", "panel",
    "panels", "display", "displays", "scanner", "scanners", "printer",
    "printers", "wire", "wires", "cable", "cables", "adapter", "adapters",
    "adaptor", "adaptors", "accessory", "accessories", "component",
    "components", "assembly", "assemblies", "part", "parts",
})

_ALPHA_RE = re.compile(r"[a-z]+")


def _alpha_tokens(text, min_len=4):
    return {t for t in _ALPHA_RE.findall((text or "").lower()) if len(t) >= min_len}


# Real false positive found live 2026-09-18 (spot-checking this feature
# against SEKISUI DIAGNOSTICS, LLC's actual catalog, oem_id 8107): "OSOM"
# is Sekisui's own product-LINE brand (not the OEM's company name, so
# oem_name-token exclusion doesn't catch it) spanning dozens of otherwise
# unrelated test kits (COVID, strep, Trich, BV, ...) -- one Trich-specific
# IFU's title shares "osom" with 40 of the OEM's 149 devices (26.8%),
# which _family_tokens (checked only against the single device being
# compared) had no way to see. "test"/"control"/"assay" showed the same
# shape at 18.1%/6.7%/19.5%. A real product-family token should be
# specific to a handful of sibling devices, not span a large slice of the
# WHOLE OEM catalog -- so this is computed once per
# match_devices_against_documents call, over every device's model_name,
# and any token above the frequency floor is excluded catalog-wide, the
# same "a coincidental shared token is not identity evidence" principle
# as GENERIC_MEASUREMENT_STOPWORDS/_has_only_generic_overlap, generalized
# from "the OEM's own name" to "any token this common across its catalog."
_FAMILY_TOKEN_MAX_CATALOG_FRACTION = 0.10


def _high_frequency_catalog_tokens(devices):
    """Tokens from _alpha_tokens over every device's own model_name that
    appear in more than _FAMILY_TOKEN_MAX_CATALOG_FRACTION of this OEM's
    devices -- see the note above. `max(3, ...)` keeps small catalogs
    (a handful of devices) from having every shared word excluded outright
    by an overly strict fraction."""
    if len(devices) < 3:
        return set()
    counts = {}
    for device in devices:
        for t in _alpha_tokens(device["model_name"]):
            counts[t] = counts.get(t, 0) + 1
    cutoff = max(3, int(len(devices) * _FAMILY_TOKEN_MAX_CATALOG_FRACTION))
    return {t for t, c in counts.items() if c > cutoff}


def _family_tokens(model_name, oem_name=None, catalog_wide_tokens=frozenset()):
    """
    The device's model_name reduced to candidate "product family" tokens --
    coined/brand-specific words like the acuitive.py profile's hand-built
    "citrelock"/"citrefix", generalized rather than copied per-vendor.
    Three exclusions, all real false-positive shapes found while building
    this:

    1. `_GENERIC_FAMILY_STOPWORDS` -- common device/hardware nouns that
       provide no discriminating signal on their own.
    2. The OEM's own name's tokens (`oem_name`) -- a manufacturer's brand
       name appears in essentially every one of its own documents AND
       every one of its own devices' names, so it is guaranteed to
       "overlap" without saying anything about which specific device a
       document covers. Confirmed live: "Microstream CO2 Extension"
       (a real device) vs. a document titled "Microstream Advance Adult
       Nasal CO2 Filter Line IFU" -- the *only* non-generic shared word is
       the OEM's own name, "Microstream", not real product-family
       evidence.
    3. `catalog_wide_tokens` (see `_high_frequency_catalog_tokens`) -- a
       token common across a large slice of this OEM's *entire* catalog
       (a product-LINE brand word, not the company name itself, e.g.
       Sekisui's "OSOM") is just as uninformative as the OEM's own name,
       for the same reason -- it doesn't distinguish one product family
       from another.

    Returns an empty set (family-fallback matching never attempted for
    this device) when fewer than 2 tokens survive all three exclusions --
    a single leftover word is too weak to trust alone, the same "sole
    overlap" discipline as `_has_only_generic_overlap`.
    """
    oem_tokens = _alpha_tokens(oem_name, min_len=1)
    residue = {t for t in _alpha_tokens(model_name) if t not in _GENERIC_FAMILY_STOPWORDS
               and t not in oem_tokens and t not in catalog_wide_tokens}
    return residue if len(residue) >= 2 else set()


def match_devices_against_documents(devices, documents, oem_name=None):
    """
    devices: [{"device_id", "model_name", "model_number"}, ...] -- every
        device under one OEM (db.fetch_devices_for_oem).
    documents: [{"cache_id", "url", "title", "document_category"}, ...] --
        that OEM's cached, classified document rows
        (db.fetch_cached_documents_for_oem).
    oem_name: optional -- the OEM's name, enabling the 2026-09-18
        product-family fallback pass (see module docstring and
        `_family_tokens`). Omitted (the default), the fallback never
        fires and this function's exact-match behavior is byte-identical
        to every call site written before this parameter existed.

    Returns (device_matches, oem_matches):
      device_matches: [(document, device), ...] -- one pair per real
        identifier hit or (when `oem_name` is given and the exact pass
        found nothing for that document) product-family hit; a document
        matching several devices (e.g. one PDF covering a whole model
        family) yields one pair per device, and a device with no
        identifier/family tokens of its own never matches anything. A
        family-fallback pair's `document` is a shallow copy annotated with
        `match_method='product_family'` (exact-identifier pairs carry the
        original document object, unannotated, unchanged from before this
        addition) -- callers use this to write a lower ("medium", not
        "high") confidence and to keep the two evidence tiers visibly
        separate rather than blended (see docs/2026-09-08-oem-document-
        pipeline-status.md's "never blended" convention).
      oem_matches: [document, ...] -- Compliance Certificate/Warranty
        Document rows (always), any Calibration Certificate row that
        matched zero devices (original category, unchanged behavior), and
        (2026-09-18) any DEVICE_ONLY_CATEGORIES document that still
        matched zero devices after both passes -- annotated with
        `document_category='Unmatched Reference'` and
        `original_document_category=<its real category>` so it's staged
        as a link instead of dropped, per the module docstring.

    A document whose document_category isn't one of the three sets above
    (defensive only -- classify_document's keyword table and these sets
    are meant to stay in lockstep) is silently skipped.
    """
    device_id_tokens = [
        (device, _identifier_tokens(device["model_number"]) | _identifier_tokens(device["model_name"]))
        for device in devices
    ]
    device_family_tokens = []
    if oem_name:
        catalog_wide_tokens = _high_frequency_catalog_tokens(devices)
        device_family_tokens = [
            (device, _family_tokens(device["model_name"], oem_name, catalog_wide_tokens))
            for device in devices
        ]

    device_matches = []
    oem_matches = []
    for document in documents:
        category = document["document_category"]
        if category in OEM_ONLY_CATEGORIES:
            oem_matches.append(document)
            continue
        if category not in DEVICE_ONLY_CATEGORIES and category not in DEVICE_WITH_OEM_FALLBACK_CATEGORIES:
            continue

        doc_tokens = _identifier_tokens(document["url"]) | _identifier_tokens(document["title"])
        matched_any = False
        if doc_tokens:
            for device, id_tokens in device_id_tokens:
                if not id_tokens:
                    continue
                shared = id_tokens & doc_tokens
                if shared and not _has_only_generic_overlap(shared):
                    device_matches.append((document, device))
                    matched_any = True

        if not matched_any and device_family_tokens:
            doc_alpha_tokens = _alpha_tokens(document["url"]) | _alpha_tokens(document["title"])
            if doc_alpha_tokens:
                family_document = {**document, "match_method": "product_family"}
                for device, family_tokens in device_family_tokens:
                    if family_tokens and (family_tokens & doc_alpha_tokens):
                        device_matches.append((family_document, device))
                        matched_any = True

        if not matched_any:
            if category in DEVICE_WITH_OEM_FALLBACK_CATEGORIES:
                oem_matches.append(document)
            elif category in DEVICE_ONLY_CATEGORIES:
                oem_matches.append({
                    **document,
                    "document_category": "Unmatched Reference",
                    "original_document_category": category,
                })

    return device_matches, oem_matches
