"""
Rule-based asset classification -- no LLM, consistent with the rest of
this codebase (no AI/LLM SDK anywhere in cost/ or address/ either).

Phase 1 scope: only two buckets, Drawing vs Photo -- the narrow slice of
the eventual 13-category taxonomy (User Manual, IFU, Wiring Diagram,
Warranty Document, Specification Sheet, Installation Guide, Service
Manual, Calibration Certificate, Compliance Certificate, Preventive
Maintenance Checklist, Photo, Drawing, Other) that Phase 2 will classify
into. Same keyword-table shape either way, so widening to the full
taxonomy later is additive, not a rewrite.
"""
import re

# Checked in order -- a drawing/diagram/schematic keyword in the filename
# or alt-text wins over the bare-image-extension default. Deliberately
# narrow for Phase 1 (a handful of unambiguous keywords) since a false
# "Drawing" classification just means a real photo gets mislabeled, not
# lost -- the row still lands in staging either way for a reviewer to
# recategorize.
DRAWING_KEYWORDS = ("drawing", "diagram", "schematic", "dimension", "cad")

# Non-product images a distributor/OEM product page routinely also links --
# never worth staging as a device Photo.
JUNK_KEYWORDS = ("logo", "icon", "sprite", "banner", "favicon", "placeholder", "spinner")

_KEYWORD_RE = re.compile(r"[a-z]+")


def _tokens(text):
    return set(_KEYWORD_RE.findall((text or "").lower()))


def is_junk_image(url, alt_text=None):
    """
    True if this is almost certainly not a device product photo -- a site
    logo, a nav icon, a tracking pixel, etc. Checked before classify_asset
    even runs, since these should be discarded outright, not classified.
    """
    tokens = _tokens(url) | _tokens(alt_text)
    return bool(tokens & set(JUNK_KEYWORDS))


def classify_asset(link_text=None, url=None, alt_text=None):
    """
    Returns (asset_type, method, reasons). Phase 1: 'Drawing' if a drawing
    keyword appears in the filename/link-text/alt-text, else 'Photo' --
    the only two types this tool's Phase 1 discovery tiers ever produce.
    """
    tokens = _tokens(link_text) | _tokens(url) | _tokens(alt_text)
    hit = tokens & set(DRAWING_KEYWORDS)
    if hit:
        return "Drawing", "filename_keyword", [f"drawing_keyword={sorted(hit)}"]
    return "Photo", "extension_default", ["no drawing/diagram keyword found"]


# Phase 2's 10-category taxonomy (11 minus 'Other', dropped per the design
# doc's resolved open question 3 -- too ambiguous to be reviewable). Checked
# in order, most specific first, same "first hit wins" convention as
# DRAWING_KEYWORDS above -- e.g. "wiring" must be checked before the bare
# "manual" fallback, since a combined document can legitimately contain
# both words.
_DOCUMENT_CATEGORY_KEYWORDS = (
    ("Wiring Diagram", ("wiring",)),
    ("IFU", ("ifu",)),
    ("Calibration Certificate", ("calibration",)),
    ("Compliance Certificate", ("compliance",)),
    ("Warranty Document", ("warranty",)),
    ("Preventive Maintenance Checklist", ("maintenance", "checklist")),
    ("Specification Sheet", ("specification", "spec", "specs", "datasheet")),
    ("Installation Guide", ("installation", "install")),
)

_IFU_PHRASE = "instructions for use"

# Non-English fallback for _DOCUMENT_CATEGORY_KEYWORDS (2026-09-18): the
# English-only keyword table above never classifies a non-English document
# title/filename, so before this addition such a document was silently
# never even cached (classify_document returning None means the caller,
# discovery/document_crawl.py, leaves it uncached entirely) -- this is why
# one-time-buy OEMs with a non-English site produced zero documents, not
# even a link. Same curated, narrow, unambiguous-term discipline as
# verify_candidates.py's MEDICAL_VOCAB_NONENGLISH (added 2026-09-14 for the
# analogous OEM-website-verification gap): a handful of unambiguous terms
# per language, covering the languages actually seen in this catalog's OEM
# population (Chinese, Japanese, Korean, German, French, Spanish, Italian).
# Not an exhaustive translation -- just enough to stop a real non-English
# IFU/manual/spec-sheet from being silently discarded. Checked as raw
# substrings (not _tokens, which only extracts [a-z]+ runs and would never
# even see non-Latin script) against the full url+title+link_text string.
_DOCUMENT_CATEGORY_KEYWORDS_NONENGLISH = (
    ("IFU", ("使用说明书", "使用說明書", "取扱説明書", "사용설명서",
             "gebrauchsanweisung", "mode d'emploi", "instrucciones de uso",
             "istruzioni per l'uso")),
    ("User Manual", ("用户手册", "用戶手冊", "ユーザーマニュアル", "사용자설명서",
                      "bedienungsanleitung", "manuel d'utilisation",
                      "manual de usuario", "manuale d'uso")),
    ("Service Manual", ("维修手册", "維修手冊", "サービスマニュアル", "서비스매뉴얼",
                         "servicehandbuch", "manuel d'entretien",
                         "manual de servicio")),
    ("Specification Sheet", ("规格书", "規格書", "仕様書", "사양서", "datenblatt",
                              "fiche technique", "hoja de especificaciones")),
    ("Installation Guide", ("安装指南", "安裝指南", "設置ガイド", "설치안내서",
                             "installationsanleitung", "guide d'installation",
                             "guía de instalación")),
    ("Calibration Certificate", ("校准证书", "校準證書", "校正証明書", "교정증명서",
                                  "kalibrierzertifikat", "certificat d'étalonnage")),
    ("Compliance Certificate", ("合规证书", "合規證書", "適合証明書", "적합인증서",
                                 "konformitätserklärung", "certificat de conformité")),
    ("Warranty Document", ("保修文件", "保固文件", "保証書", "보증서",
                            "garantieschein", "certificat de garantie",
                            "certificado de garantía")),
    ("Wiring Diagram", ("接线图", "接線圖", "配線図", "배선도", "schaltplan",
                         "schéma de câblage")),
    ("Preventive Maintenance Checklist", ("预防性维护清单", "預防性維護清單",
                                           "予防保守チェックリスト",
                                           "예방정비체크리스트",
                                           "wartungscheckliste")),
)


def classify_document(url=None, title=None, link_text=None, translate=None):
    """
    Returns (document_category, method, reasons) for one of Phase 2's 10
    taxonomy categories (11 minus 'Other'), or None if nothing matches --
    unlike classify_asset (which always returns Photo as a default), an
    unrecognized document is never guessed into a category; the caller
    (discovery/document_crawl.py) leaves it uncached entirely. See the
    design doc's resolved open question 3.

    "Service Manual" needs both 'service' and 'manual' tokens present (not
    just 'service' alone, and not just 'manual' alone -- that's the "User
    Manual" fallback) -- checked as a special case since it's the only
    category in this taxonomy that requires two keywords together rather
    than any-of-a-set.

    Classification order: English keywords -> the IFU phrase -> Service
    Manual's two-keyword special case -> the bare User Manual fallback ->
    the curated non-English keyword table (`_DOCUMENT_CATEGORY_KEYWORDS_
    NONENGLISH`, added 2026-09-18) -> (only if `translate` is given) a
    title/filename-only machine-translation retry.

    `translate`: an optional injectable seam (str -> str | None), same
    "default preserves prior behavior" seam convention as oem_tier_scout's
    `fetch=`/`robots=` params -- when omitted (the default), behavior is
    byte-identical to before this parameter existed. When given and every
    keyword table above still finds nothing, `translate` is called once on
    the best available text (title, else link_text, else url) and the
    *title/filename only* (not any PDF body text -- full-document
    translation is a separate, not-yet-built phase) is re-classified in
    English. A successful translated classification is tagged method=
    'translated_keyword' and its `reasons` carry both the original and
    translated text for reviewer provenance. `translate` raising, or
    returning None/empty, is treated as "translation unavailable" -- same
    as every other classification miss, this function still returns None,
    never raises.
    """
    tokens = _tokens(url) | _tokens(title) | _tokens(link_text)
    raw = " ".join(t for t in (url, title, link_text) if t).lower()

    for category, keywords in _DOCUMENT_CATEGORY_KEYWORDS:
        hit = tokens & set(keywords)
        if hit:
            return category, "filename_keyword", [f"keyword={sorted(hit)}"]

    if _IFU_PHRASE in raw:
        return "IFU", "phrase_match", [f"phrase={_IFU_PHRASE!r}"]

    if "service" in tokens and "manual" in tokens:
        return "Service Manual", "filename_keyword", ["keyword=['manual', 'service']"]

    if tokens & {"manual", "userguide"}:
        hit = tokens & {"manual", "userguide"}
        return "User Manual", "filename_keyword", [f"keyword={sorted(hit)}"]

    for category, terms in _DOCUMENT_CATEGORY_KEYWORDS_NONENGLISH:
        hit = tuple(t for t in terms if t in raw)
        if hit:
            return category, "nonenglish_keyword", [f"keyword={hit}"]

    if translate is not None:
        source_text = title or link_text or url
        try:
            translated = translate(source_text)
        except Exception:
            translated = None
        if translated:
            result = classify_document(url=url, title=translated, link_text=link_text)
            if result is not None:
                category, _method, reasons = result
                return category, "translated_keyword", reasons + [
                    f"original_title={source_text!r}", f"translated_title={translated!r}",
                ]

    return None
