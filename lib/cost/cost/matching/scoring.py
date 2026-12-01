"""
Fuzzy match scoring: decides how confident we are that a scraped
product page is actually the same device as a catalog row.

No shared ID exists between our catalog (model_name/model_number, which
are descriptive strings) and distributor SKUs, so this scores similarity
instead of doing an exact-key join.

This module is pure (no I/O, no DB) by design so it can be unit-tested in
isolation -- see ../../tests/test_match_scoring.py for the regression
cases (known-good match, size/pack-size mismatch hard caps) caught during
the pilot.

String normalization primitives (normalize_text/normalize_for_fuzzy/
alnum_tokens) and confidence banding (confidence_band) are shared with
other tools and live in common.text_match / common.bands -- re-exported
here so existing callers (`from cost.matching.scoring import score_match,
confidence_band`) keep working unchanged.
"""
import re
from urllib.parse import urlparse

from rapidfuzz import fuzz

from common.bands import CONFIDENCE_BANDS, confidence_band  # noqa: F401  (re-exported)
from common.text_match import alnum_tokens, normalize_for_fuzzy, normalize_text  # noqa: F401  (re-exported)

PACK_RE = re.compile(r"(\d+)\s*(?:/|per\s+)?\s*(?:cs|case|ea|each|pk|pack)|(?:cs|case)\s*/\s*(\d+)", re.IGNORECASE)
SIZE_WORDS = ["small", "intermediate", "medium", "large", "infant", "pediatric", "adult", "mini"]

# Filler words in official device_category labels ("Tinted non-prescription
# spectacles") that carry no product-identity signal -- filtered out before
# checking whether a candidate shares any real category vocabulary.
CATEGORY_STOPWORDS = {
    "non", "and", "or", "of", "for", "with", "the", "a", "an", "in", "on",
    "to", "by", "is", "are", "not", "other", "general", "type", "types",
    "device", "devices", "system", "systems", "product", "products",
}
CATEGORY_MATCH_THRESHOLD = 75

# A short alphanumeric code (letters then digits, e.g. "dl1") followed by
# more digits and/or letters.
_ALNUM_CODE_RE = re.compile(r"^([a-z]+)(\d[\da-z]*)$")

# Generic part/category nouns that show up as the *entire* exact_token_overlap
# between two genuinely different products purely because they're the same
# kind of thing, not the same specific item -- real false positives found via
# a live spot-check of images_documents' device_asset_staging duplicate-image
# report, 2026-07-23: "NICRALLIUM TA6VELI Disc" -> "Taxo A Bacitracin Disc"
# (shared "disc"), "ROOT ELEVATOR DAVIS #5" -> "Skil-Care Foot Elevator"
# (shared "elevator"), "Hex screwdriver SW2.5mm" -> "Hex Driver 1.25mm"
# (shared "hex"), "Radlink Sensor" -> "Surgident Sensor Gauge" (shared
# "sensor", medium-band false positive), "C5-2 Transducer" -> "Dale ...
# Transducer Holder" (shared "transducer", medium-band false positive). Same
# "a coincidental shared word is not real identity evidence" principle as
# non_oem_exact_overlap below, just for a generic part noun instead of the
# OEM's own name.
GENERIC_PART_STOPWORDS = {"disc", "elevator", "hex", "sensor", "transducer"}


def _has_only_generic_overlap(exact_overlap, oem_name):
    """
    True when exact_token_overlap's only evidence, once the OEM's own name
    is excluded, is one or more GENERIC_PART_STOPWORDS words and nothing
    else -- i.e. no brand-specific token, model code, or SKU also overlaps.
    A real, brand-specific overlap alongside a generic word (e.g. "screw"
    AND "xyz100") is untouched by this guard; it only fires when the
    generic word is the *sole* overlap.
    """
    non_oem = exact_overlap - alnum_tokens(oem_name)
    return bool(non_oem) and non_oem <= GENERIC_PART_STOPWORDS


def _has_conflicting_numeric_identifier(our_tokens, their_tokens):
    """
    True when our identity has its own plain-numeric token (e.g. "811")
    that appears nowhere in the candidate, while the candidate carries a
    DIFFERENT plain-numeric token of its own (e.g. "810") -- generic
    shared scaffolding words ("doppler", "model") plus oem_domain_match
    can otherwise inflate the score as if these were the same product,
    when the one token that actually distinguishes them conflicts
    outright. Real case: Parks Medical Electronics' whole 811-BTS/806-CB/
    812/etc. Doppler product line matched "DOPPLER MODEL 810-A KIT" or
    "DOPPLER MODEL 909 24V" -- clearly different real products sharing
    only the "DOPPLER MODEL" scaffold. Restricted to tokens of length >=2
    to avoid tripping on trivial single-digit numbers (pack counts,
    version digits) that aren't real model identifiers; this is the
    plain-numeric counterpart to _has_mismatched_model_code above, which
    only covers letter-prefixed codes like "dl1"/"dl100".
    """
    our_numeric = {t for t in our_tokens if t.isdigit() and len(t) >= 2}
    if not our_numeric or (our_numeric & their_tokens):
        return False
    their_numeric = {t for t in their_tokens if t.isdigit() and len(t) >= 2}
    return bool(their_numeric)


def _oem_identity_token(oem_name):
    """
    The first meaningful (>=3 alnum chars) word of oem_name -- skips short
    prefixes/initials (e.g. "L" in "L PERRIGO COMPANY", "GP" in "GP -
    IMPLANT LTD"; 384 real OEMs, 3.3% of the catalog, have a <=2-char
    first word) that would otherwise let fuzz.partial_ratio's oem_bonus
    check below fire on almost any candidate title -- a 1-2 character
    string is trivially "found" in nearly any text. Real false positive:
    "Good Sense Pen Needles" (oem_name "L PERRIGO COMPANY") matched an
    unrelated "Iodine" listing at medium confidence purely because
    oem_first="l". Returns None (oem_bonus simply won't fire) if no word
    clears 3 chars -- same as an OEM name with no findable identity token.
    """
    for word in (oem_name or "").split():
        alnum = re.sub(r"[^a-z0-9]", "", word.lower())
        if len(alnum) >= 3:
            return alnum
    return None


def _has_mismatched_model_code(our_tokens, their_tokens):
    """
    True when our identity (model_name/model_number) contains an
    alphanumeric code (e.g. "dl1") sharing a letter-prefix with a
    different-suffix code in the candidate (e.g. "dl100"), and no
    candidate token matches one of our codes exactly. RapidFuzz's
    partial_ratio treats a short code as a near-perfect match of a longer
    code it happens to be a literal substring of -- real case:
    "DermLite DL1" scored name_score=100 against "DermLite DL100", a
    genuinely different product, purely because "dl1" is a substring of
    "dl100". Same "a disagreeing identifier means a different real
    product" principle as the pack_size/size_word hard caps below, for
    the case those don't cover. An exact code match anywhere in the
    candidate (e.g. an accessory page listing "DL3/DL3N") is treated as
    real corroborating evidence, not a collision -- exact_token_overlap
    already rewards that case above.
    """
    our_codes = {t: m.groups() for t in our_tokens if (m := _ALNUM_CODE_RE.match(t))}
    if not our_codes:
        return False
    their_codes = {t: m.groups() for t in their_tokens if (m := _ALNUM_CODE_RE.match(t))}
    if set(our_codes) & set(their_codes):
        return False
    return any(
        our_prefix == their_prefix and our_suffix != their_suffix
        for our_prefix, our_suffix in our_codes.values()
        for their_prefix, their_suffix in their_codes.values()
    )


def normalize_pack_size(text):
    """Extract a pack quantity from strings like 'cs/10', '10/cs', '10 per case'."""
    if not text:
        return None
    m = PACK_RE.search(text)
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def find_size_word(text):
    text = (text or "").lower()
    for word in SIZE_WORDS:
        if word in text:
            return word
    return None


def category_tokens(device_category):
    """
    Significant tokens from the device's official category label (e.g.
    'Tinted non-prescription spectacles' -> {tinted, prescription,
    spectacles}). Reuses alnum_tokens' >=3-char tokenization, filtered
    through CATEGORY_STOPWORDS to drop filler words that don't identify a
    product type.
    """
    return {t for t in alnum_tokens(device_category) if t not in CATEGORY_STOPWORDS}


def category_corroborated(tokens, candidate_title):
    """
    Does the candidate title share any real category vocabulary with
    `tokens`, allowing for wording differences ('spectacles' vs
    'sunglasses')? Fuzzy (partial_ratio), not literal overlap -- a
    genuinely correct match described in different retail language must
    still pass. Returns True when there's nothing to check (no tokens),
    since the category-mismatch guard only fires when it actually has a
    signal to check against.
    """
    if not tokens:
        return True
    return any(
        fuzz.partial_ratio(token, candidate_title) >= CATEGORY_MATCH_THRESHOLD
        for token in tokens
    )


def score_match(oem_name, model_name, model_number, candidate_title, candidate_url="",
                device_category=None):
    """
    Returns dict: {score: 0-100, reasons: [...], pack_match: bool|None}

    score is a weighted blend of:
      - token_set_ratio(model_name, candidate_title)   -- ignores word order/extra words
      - partial_ratio(model_number, candidate_title)    -- catches substrings
      - OEM name mention bonus
      - pack size agreement bonus/penalty
    """
    reasons = []
    raw_candidate_title = normalize_text(candidate_title)
    # Lowercased copy for case-insensitive comparisons (OEM-name bonus,
    # category-vocabulary guard) -- catalog OEM names are routinely ALL
    # CAPS while distributor titles vary, and fuzz.partial_ratio does no
    # case folding of its own (confirmed: partial_ratio("SAGEMAX",
    # "...Sagemax...") = 14 vs partial_ratio("Sagemax", "...Sagemax...")
    # = 100 -- a silent 10-point OEM-bonus loss, and a false
    # category-vocabulary mismatch capping an ALL-CAPS title at 49 when
    # the same title in mixed case scores 81).
    raw_candidate_title_lower = raw_candidate_title.lower()
    raw_model_number = normalize_text(model_number)
    candidate_title = normalize_for_fuzzy(candidate_title)
    model_name = normalize_for_fuzzy(model_name)
    model_number = normalize_for_fuzzy(model_number)

    # Blend of 4 rapidfuzz metrics rather than 2: token_sort_ratio catches
    # reordered words (e.g. "Wrist Stat-A-Dyne" vs "Stat-A-Dyne Wrist"),
    # plain ratio rewards near-verbatim matches (OEM's own product titles),
    # in addition to the original token_set/partial_ratio pair.
    name_score = max(
        fuzz.token_set_ratio(model_name, candidate_title),
        fuzz.partial_ratio(model_name, candidate_title),
        fuzz.token_sort_ratio(model_name, candidate_title),
        fuzz.ratio(model_name, candidate_title),
    )
    number_score = max(
        fuzz.partial_ratio(model_number, candidate_title),
        fuzz.token_sort_ratio(model_number, candidate_title),
    )

    # Exact alphanumeric token overlap (e.g. catalog model_number "80710"
    # literally appears in the candidate title) is a much stronger signal
    # than fuzzy string distance -- reward it directly.
    model_name_tokens = alnum_tokens(model_name)
    model_number_tokens = alnum_tokens(model_number)
    our_tokens = model_name_tokens | model_number_tokens
    their_tokens = alnum_tokens(candidate_title)
    exact_overlap = our_tokens & their_tokens
    exact_bonus = 0
    if our_tokens:
        overlap_frac = len(exact_overlap) / len(our_tokens)
        exact_bonus = round(15 * overlap_frac)
        if exact_bonus:
            reasons.append(f"exact_token_overlap={sorted(exact_overlap)} (+{exact_bonus})")

    # An OEM's own name trivially appears in nearly every one of its own
    # product titles -- overlap on *just* that token is not the "real,
    # brand-specific product-line token" evidence the category-mismatch
    # relaxation below requires (real case: SAGEMAX's relaxed match shared
    # "nexxzr", the product LINE name; DermLite's false-positive "DermLite
    # DL1" -> "DermLite carbon" shared only "dermlite", the OEM name
    # itself, and should NOT have been relaxed).
    non_oem_exact_overlap = exact_overlap - alnum_tokens(oem_name)

    oem_bonus = 0
    oem_domain_match = False
    oem_first = _oem_identity_token(oem_name)
    if oem_first:
        oem_tokens_present = fuzz.partial_ratio(oem_first, raw_candidate_title_lower) > 70
        # Compare against the URL's host only, not the whole URL -- a
        # distributor product slug that happens to contain the brand name
        # (e.g. tigermedical.com/products/acme-gauze-4x4) is not "fetched
        # from the OEM's own domain".
        oem_domain_match = bool(candidate_url) and oem_first in urlparse(candidate_url).netloc.lower()
        if oem_tokens_present or oem_domain_match:
            # Fetching from the OEM's own domain is stronger evidence than
            # just mentioning the OEM name in a title -- weight it higher.
            oem_bonus = 18 if oem_domain_match else 10
            reasons.append("oem_domain_match" if oem_domain_match else "oem_name_present")

    our_pack = normalize_pack_size(raw_model_number)
    their_pack = normalize_pack_size(raw_candidate_title)
    pack_match = None
    pack_adjust = 0
    if our_pack is not None and their_pack is not None:
        pack_match = our_pack == their_pack
        pack_adjust = 15 if pack_match else -20
        reasons.append(f"pack_size {'match' if pack_match else 'MISMATCH'} ({our_pack} vs {their_pack})")

    our_size = find_size_word(model_name) or find_size_word(model_number)
    their_size = find_size_word(candidate_title)
    size_adjust = 0
    size_mismatch = False
    if our_size and their_size:
        size_mismatch = our_size != their_size
        size_adjust = 10 if not size_mismatch else -35
        reasons.append(f"size_word {'match' if not size_mismatch else 'MISMATCH'} ({our_size} vs {their_size})")

    # A strong model_number match is harder-to-fake evidence than a fuzzy
    # title/category comparison -- if the catalog's actual SKU clearly
    # shows up in the candidate, trust that over category wording, since
    # official taxonomy terms ("spectacles") and retail terms
    # ("sunglasses") are true synonyms that fuzzy string matching cannot
    # bridge (verified: partial_ratio("spectacles", "...sunglasses...")
    # scores ~40, nowhere near a usable threshold). Without this escape
    # hatch, a genuinely correct match with a strong SKU hit (real test
    # case: Foster Grant FG-AV-100) got wrongly capped alongside the
    # actual false positive it was meant to catch.
    #
    # number_score alone isn't enough to trust, though: it's a *fuzzy*
    # metric and can independently reach 80+ on pure string-alignment luck
    # with zero real identifying signal (real false positives: model_number
    # "suction 10" fuzzy-matched a dimension string "10\"D"; model_number
    # "Yellow" exact-token-matched an unrelated product's color variant).
    # Both lack a digit-bearing token actually shared with the candidate --
    # unlike FG-AV-100/80710, which share "100"/"80710" verbatim. Require
    # that concrete evidence, not just the fuzzy score, before skipping the
    # category check.
    number_overlap = model_number_tokens & their_tokens
    number_id_confirmed = any(any(ch.isdigit() for ch in t) for t in number_overlap)
    strong_number_match = number_score >= 80 and number_id_confirmed
    tokens = category_tokens(device_category)
    # A category token that's already in model_name provides no
    # *independent* corroboration -- e.g. category "Dental suction system"
    # and model_name "Suction machine" both contain "suction", so finding
    # "suction" in a candidate title trivially "corroborates" even when the
    # candidate is a wrong-product-type accessory (real false positive:
    # device_id 9625, an accessory cover, not the suction machine itself).
    # Only tokens the category contributes beyond what model_name already
    # said count as real signal.
    independent_category_tokens = tokens - model_name_tokens
    category_check_applies = bool(independent_category_tokens) and not strong_number_match
    category_mismatch = (
        category_check_applies
        and not category_corroborated(independent_category_tokens, raw_candidate_title_lower)
    )
    if category_mismatch:
        reasons.append(f"no category-vocabulary match (category={device_category!r})")

    base = 0.55 * name_score + 0.15 * number_score
    score = max(0, min(100, base + exact_bonus + oem_bonus + pack_adjust + size_adjust))
    if category_mismatch:
        # A generic/single-word model_name (e.g. a licensed franchise name
        # like "DISNEY") scores a near-perfect name_score against *any*
        # candidate mentioning that word, regardless of product type --
        # real case: device_id 74009 (FGX International, category "Tinted
        # non-prescription spectacles" -- Disney-licensed sunglasses)
        # scored 68.1/medium against unrelated Disney-branded dental-office
        # stickers, purely on the shared word "Disney". Nothing else here
        # (no size/pack signal on either side) would have caught it. That
        # case had NO oem_domain_match (medute.com, a third-party
        # distributor, not FGX's own site) and its overlap was a
        # licensed-character name shared with an unrelated product.
        #
        # Relaxed (not skipped) to <=79/medium when the candidate IS on the
        # OEM's own domain AND shares a real exact_token_overlap (not a
        # coincidental word) -- real case: device_id 121456 (SAGEMAX
        # BIOCERAMICS), a genuine product-line photo on sagemax.com for
        # "NexxZr T" scored only 49/low because the exact SKU variant code
        # never appears on the family-level marketing page. This is the
        # common "one family photo, many SKU variants" pattern in
        # dental/orthopaedic catalogs (shades, sizes, screw lengths) --
        # oem_domain_match + a real brand-specific token overlap is
        # identity evidence the Disney case never had.
        if oem_domain_match and non_oem_exact_overlap:
            score = min(score, 79.0)
            reasons.append(
                "category-vocabulary mismatch relaxed to medium "
                "(oem_domain_match + exact_token_overlap)"
            )
        else:
            score = min(score, 49.0)
            reasons.append("capped at <=49 due to no category-vocabulary match")
    if size_mismatch:
        # A disagreeing size/variant word (Small vs Large, etc.) means this is
        # very likely the wrong SKU regardless of how well everything else
        # scores -- never let it read as "medium" or "high" confidence.
        score = min(score, 49.0)
        reasons.append("capped at <=49 due to size_word MISMATCH")
    if pack_match is False:
        # A disagreeing pack size (cs/25 vs cs/50) means the matched price is
        # for a different quantity/unit price entirely -- same hard-cap
        # treatment as size mismatch, since token-overlap/domain bonuses can
        # otherwise out-vote a real pack-size disagreement back to "medium".
        score = min(score, 49.0)
        reasons.append("capped at <=49 due to pack_size MISMATCH")
    if _has_mismatched_model_code(our_tokens, their_tokens):
        # A short model code (e.g. "dl1") that's a literal substring of a
        # different, longer code in the candidate (e.g. "dl100") makes
        # partial_ratio read it as a near-perfect match -- same "a
        # disagreeing identifier means a different real product" principle
        # as size/pack above, just for the case those don't cover.
        score = min(score, 49.0)
        reasons.append("capped at <=49 due to mismatched model code (short code is a substring of a different one)")
    if _has_conflicting_numeric_identifier(our_tokens, their_tokens):
        # A plain numeric identifier (e.g. "811") entirely absent from the
        # candidate, whose own different number ("810") sits in the same
        # scaffold position, is the bare-number counterpart to the
        # mismatched-code cap above -- same treatment.
        score = min(score, 49.0)
        reasons.append("capped at <=49 due to conflicting numeric model identifier")
    if _has_only_generic_overlap(exact_overlap, oem_name):
        # The only exact_token_overlap is a generic part/category noun
        # ("disc", "sensor", ...) -- real evidence that these are the same
        # *kind* of product, not that they're the *same* product. See
        # GENERIC_PART_STOPWORDS for the real false positives this caught.
        score = min(score, 49.0)
        reasons.append(
            f"capped at <=49 due to generic-only overlap {sorted(exact_overlap - alnum_tokens(oem_name))}"
        )

    reasons.insert(0, f"name_score={name_score:.0f} number_score={number_score:.0f}")

    return {
        "score": round(score, 1),
        "reasons": reasons,
        "pack_match": pack_match,
    }
