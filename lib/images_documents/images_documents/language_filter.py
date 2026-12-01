"""
Shared English-language gate for document pipelines (Siemens, Baxter, and
any future OEM pipeline built on the same process_match(conn, s3, m,
dry_run) pattern).

Two entry points:
  - should_move_forward(text, ...): the underlying langdetect check
    against arbitrary text. Works well on real paragraph-length text; on
    short single-line strings (titles) it's unreliable in both directions
    -- see SHORT_TEXT_CONFIDENCE_THRESHOLD below.
  - should_move_forward_document(pdf_bytes, title=, description=): the
    gate pipelines should actually call. Confirmed live 2026-08-11 that
    neither Siemens' nor Baxter's API exposes a language field, and that
    titles alone (Siemens: "syngo.CT Pulmo 3D IFU VB40"; jargon/version-
    code-heavy) send langdetect's n-gram model wrong often enough --
    sometimes `en` doesn't even appear in the candidate list -- that no
    confidence threshold on title text alone is reliable. This function
    extracts real text from the downloaded PDF itself (via pdf_text.py)
    and checks that instead, since that's what should_move_forward()'s
    paragraph-block logic was actually built for; it only falls back to
    title/description when a PDF has no usable extractable text (scanned/
    image-only documents).
"""
from langdetect import DetectorFactory, detect_langs

from images_documents.pdf_text import extract_pdf_text

# Deterministic language classification -- langdetect's detector is seeded
# from a PRNG internally; without a fixed seed, the same input can flip
# results between runs.
DetectorFactory.seed = 0

# langdetect's n-gram model is unreliable on short strings -- confirmed
# live 2026-08-11 against the Baxter batch: "Life2000 Ventilation System
# Quick Start Guide" (a real, unambiguous English title) only scores
# en:0.56/de:0.44, well under the 0.9 confidence bar the original snippet
# used (tuned for classifying full multi-paragraph document text, not a
# 5-10 word title). Callers passing title/description metadata -- the
# only text available before a document is downloaded in this project's
# pipelines -- should use this lower bar instead of the function's
# full-text-oriented 0.9 default, to avoid wrongly blocking genuine
# English titles. This does not risk foreign titles slipping through:
# every foreign sample checked (Portuguese/German/French/Italian, all
# 15-75 chars) scored its own language at >=0.9998 with no `en` entry in
# its predictions at all, so lowering the bar only helps ambiguous-but-
# real-English titles clear it -- it doesn't lower the bar for foreign text.
SHORT_TEXT_CONFIDENCE_THRESHOLD = 0.5

# Below this many extracted characters, treat a PDF as having no usable
# text layer (a scanned/image-only document, or every page pdf_text.py
# tried up to its max_pages cap was too thin to reach its own min_chars
# target) and fall back to the title/description check instead of
# trusting the extraction. Matches pdf_text.extract_pdf_text's default
# min_chars=500 (with a little headroom below it) -- a lower bar here
# previously let a 109-char cover-page snippet (mostly
# "siemens-healthineers.com" / "Symbia Pro.specta" brand boilerplate)
# get trusted as "substantial" and wrongly scored as pure English by
# langdetect, when the real document was Ukrainian -- confirmed live
# 2026-08-11. extract_pdf_text no longer returns snippets that thin
# except for genuinely sparse-text documents, which is exactly the case
# this fallback exists for.
MIN_EXTRACTED_TEXT_LENGTH = 400


def should_move_forward(text, confidence_threshold=0.9, min_block_length=15, split_blocks=True):
    """
    Returns True ONLY if `text` is Pure English or Mixed WITH English.
    Returns False if `text` is purely foreign, mixed without any English,
    too short to classify, or empty.

    `text` is expected to be short pipeline metadata (a title, or a
    title+description pair joined by the caller) rather than a full
    document body. Blocks are still split on blank lines first, in case a
    caller ever does pass a longer, multi-paragraph string; if that
    produces no qualifying block (the normal case for a single-line
    title), the whole text is evaluated as one block instead of being
    blocked by the paragraph split alone.

    `split_blocks=False` disables the per-block "any block passing counts"
    behavior and evaluates `text` as a single unit instead. Confirmed
    live 2026-08-11 that per-block evaluation is unsafe for real document
    text: a 1168-page Ukrainian Siemens manual's first real block (a thin
    cover page mostly consisting of "siemens-healthineers.com" / "Symbia
    Pro.specta" English brand boilerplate) independently scored
    en:0.9999957 and made the whole call return True, even though the
    document's actual body (evaluated as one block together with that
    cover page) correctly scores uk:0.9999988. should_move_forward_document
    uses split_blocks=False for exactly this reason -- a short English
    fragment shouldn't be able to override several paragraphs of real
    foreign body text just because it happens to be its own \\n\\n block.
    """
    if not text or not text.strip():
        return False

    if split_blocks:
        blocks = [b.strip() for b in text.split("\n\n") if len(b.strip()) > min_block_length]
        if not blocks and len(text.strip()) > min_block_length:
            blocks = [text.strip()]
    else:
        blocks = [text.strip()] if len(text.strip()) > min_block_length else []

    if not blocks:
        return False

    # Scan blocks to confirm English exists anywhere in the text.
    for block in blocks:
        try:
            predictions = detect_langs(block)
            for lang in predictions:
                # If an English block passes our confidence threshold, let it proceed.
                if lang.lang == "en" and lang.prob >= confidence_threshold:
                    return True  # English detected -> Approved for pipeline
        except Exception:
            continue

    return False  # No English found -> Blocked


def should_move_forward_document(pdf_bytes, title=None, description=None):
    """
    The gate pipelines should call. Extracts real text accumulated across
    as many pages of `pdf_bytes` as needed to reach a real volume of body
    text (see pdf_text.extract_pdf_text) and checks that at the full-
    text-oriented default confidence (0.9) -- real document text is what
    should_move_forward()'s paragraph-block splitting was built for, and
    a large enough sample of it is a far stronger signal than a short
    title or a single thin cover page.

    Falls back to a title+description check (at
    SHORT_TEXT_CONFIDENCE_THRESHOLD, the lower bar tuned for short
    metadata) only when the PDF has no usable extractable text -- a
    scanned/image-only document, an encrypted PDF, or an extraction
    failure -- rather than blindly allowing or blocking those.
    """
    extracted = extract_pdf_text(pdf_bytes)
    if len(extracted.strip()) > MIN_EXTRACTED_TEXT_LENGTH:
        return should_move_forward(extracted, split_blocks=False)

    fallback_text = " ".join(t for t in (title, description) if t)
    return should_move_forward(fallback_text, confidence_threshold=SHORT_TEXT_CONFIDENCE_THRESHOLD)
