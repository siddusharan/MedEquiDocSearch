"""
PDF text extraction for the content-based language gate in
images_documents.language_filter. Neither Siemens' nor Baxter's document
pipeline previously extracted any text from a downloaded PDF (confirmed
2026-08-11 via repo-wide search); this is the first caller of pypdf in the
project (already installed in the venv, just unused until now).
"""
import io

from pypdf import PdfReader


def extract_pdf_text(pdf_bytes, min_chars=500, max_pages=15):
    """
    Returns plain text accumulated from `pdf_bytes`, page by page, until
    at least `min_chars` characters have been collected (or `max_pages`
    is reached, to bound cost on documents with little/no extractable
    text at all -- e.g. scanned image-only PDFs). Pages are joined with a
    blank line so the paragraph-block splitting in
    language_filter.should_move_forward() sees real boundaries.

    A fixed small page count (this function's original design) is NOT
    enough: confirmed live 2026-08-11 with a real 1168-page Siemens
    manual where page 1 is a thin cover page (109 chars: mostly the
    "siemens-healthineers.com" / "Symbia Pro.specta" brand boilerplate,
    with the actual Ukrainian title squeezed in) and page 2 is blank --
    langdetect scored that short, brand-text-dominated snippet as pure
    English (en:0.9999957) despite being a real Ukrainian document.
    Accumulating pages until there's a real volume of body text (this
    function stopped at page 4, 1695 chars, skipping the blank page 2)
    correctly identifies the same document as Ukrainian (uk:0.9999988) --
    a few words of English boilerplate can swamp a short extract, but
    can't swamp several paragraphs of real body text.

    Never raises -- a corrupt, encrypted, or otherwise unreadable PDF (or
    a scanned image-only PDF with no text layer at all) returns "", same
    "never raises" convention as scan_file() in
    scripts/download_scan_upload_siemens.py and
    scripts/baxter_download_scan_upload.py.
    """
    if not pdf_bytes:
        return ""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = []
        total = 0
        for page in reader.pages[:max_pages]:
            try:
                text = (page.extract_text() or "").strip()
            except Exception:
                text = ""
            if text:
                pages.append(text)
                total += len(text)
            if total >= min_chars:
                break
        return "\n\n".join(pages)
    except Exception:
        return ""
