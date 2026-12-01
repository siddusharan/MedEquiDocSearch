"""
Generic WordPress REST engine -- one `WordPressRestConfig` per vendor.
Consolidates images_documents/profiles/baylis_medtech.py and
micro_tech.py, both plain WordPress sites with no marketing search layer
in front of them (confirmed live 2026-08-19), sharing the exact same
public, unauthenticated endpoint:

    GET {media_url}?search=<term>&media_type=application&per_page=N
    -> [{"title": {"rendered": "..."}, "source_url": "https://...pdf",
         "mime_type": "application/pdf", ...}, ...]

Genuinely vendor-specific: how much the raw catalog fields need
shortening before they hit real titles (Baylis's document library
indexes full identifiers directly; Micro-Tech's only carries family-level
filenames, so a full model_name mostly misses -- see `candidate_strategy`)
and how confident a hit is (Baylis treats any title match as fully
verified; Micro-Tech only trusts a specific model_number match that way,
downgrading a bare family-word hit to "medium" since one family PDF
covers many catalog SKUs there).
"""
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import requests

IMAGES_DOCUMENTS_ROOT = Path(__file__).resolve().parent.parent.parent / "images_documents"
sys.path.insert(0, str(IMAGES_DOCUMENTS_ROOT))

from common import config as common_config  # noqa: E402
from images_documents.classification import classify_document  # noqa: E402
from images_documents.oem_api_pipeline import download_pdf  # noqa: E402
from images_documents.oem_api_profile import OemApiProfile  # noqa: E402
from images_documents.oem_api_search import normalize  # noqa: E402

CONFIRMED_MATCHES_DIR = IMAGES_DOCUMENTS_ROOT / "results"


@dataclass
class WordPressRestConfig:
    name: str
    oem_ids: list
    media_url: str
    per_page: int = 20
    # Prepended to `source_url` when the media API returns a relative path
    # instead of an absolute URL (confirmed live on Owen Mumford: a headless
    # WP setup where the REST API's own siteurl differs from what
    # `source_url` is built against -- Baylis/Micro-Tech's `source_url` is
    # already absolute, so this defaults to "" -- a no-op -- for them).
    media_base_url: str = ""

    # "raw_fields": try term_fields verbatim, in order (Baylis)
    # "leading_words": strip glyphs, drop generic tokens, try leading N
    #                   words then full model_name then model_number (Micro-Tech)
    candidate_strategy: str = "raw_fields"
    term_fields: tuple = ("model_number", "model_name")
    generic_tokens: frozenset = field(default_factory=frozenset)
    leading_word_count: int = 2
    min_single_word_len: int = 4

    # "always_high": any title-substring match is fully verified (Baylis)
    # "identifier_gated": "high" only if the matched term itself looks
    #                      like a specific identifier (has a digit, len>=6);
    #                      a bare family-word hit is "medium" (Micro-Tech)
    confidence_rule: str = "always_high"
    match_min_term_len: int = 1

    max_matches_per_device: int = 10
    default_s3_prefix: str = ""
    classification_method: str = ""


def _clean_glyphs(s):
    return re.sub(r"[®™()]", " ", s or "")


def build_profile(cfg: WordPressRestConfig) -> OemApiProfile:

    def _candidate_terms(model_number, model_name):
        if cfg.candidate_strategy == "raw_fields":
            values = {"model_number": model_number, "model_name": model_name}
            terms = []
            for f in cfg.term_fields:
                v = values.get(f)
                if v and v.strip() and v.strip() not in terms:
                    terms.append(v.strip())
            return terms
        # "leading_words"
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", _clean_glyphs(model_name))
                 if w.lower() not in cfg.generic_tokens]
        terms = []
        if len(words) >= cfg.leading_word_count:
            terms.append(" ".join(words[:cfg.leading_word_count]))
        if words and len(words[0]) >= cfg.min_single_word_len and words[0] not in terms:
            terms.append(words[0])
        if model_name and model_name.strip() and model_name.strip() not in terms:
            terms.append(model_name.strip())
        if model_number and model_number.strip() and model_number.strip() not in terms:
            terms.append(model_number.strip())
        return terms

    def _search_term(session, term):
        try:
            resp = session.get(cfg.media_url, params={"search": term, "media_type": "application",
                                                        "per_page": cfg.per_page}, timeout=15)
        except requests.RequestException:
            return
        if resp.status_code != 200:
            return
        try:
            data = resp.json()
        except ValueError:
            return
        if not isinstance(data, list):
            return
        for r in data:
            if r.get("mime_type") == "application/pdf":
                yield r

    def _match_result(norm_term, r, term=None):
        title = (r.get("title") or {}).get("rendered") or ""
        if not (norm_term and len(norm_term) >= cfg.match_min_term_len and norm_term in normalize(title)):
            return None
        if cfg.confidence_rule == "always_high":
            return "title", title  # high (default)
        # "identifier_gated"
        term_is_identifier = bool(term) and any(ch.isdigit() for ch in term) and len(term) >= 6
        if term_is_identifier:
            return "title", title  # high (default)
        return "title", title, "medium"

    def _doc_id(r):
        return r.get("id")

    def _doc_title(r):
        return (r.get("title") or {}).get("rendered")

    def _extra_fields(r):
        return {"source_url": r.get("source_url"), "slug": r.get("slug")}

    def _build_source_url(m):
        url = m["source_url"]
        if cfg.media_base_url and url and url.startswith("/"):
            return cfg.media_base_url + url
        return url

    def _download(m, session):
        return download_pdf(_build_source_url(m), session=session, headers=common_config.SHARED_HTTP_HEADERS,
                             timeout=30)

    def _classify(m):
        result = classify_document(url=_build_source_url(m), title=m["title"])
        return result[0] if result else "Specification Sheet"

    def _s3_key_for(m):
        return f"{m['document_id']}.pdf"

    return OemApiProfile(
        name=cfg.name,
        oem_ids=cfg.oem_ids,
        out_path=str(CONFIRMED_MATCHES_DIR / f"{cfg.name}_confirmed_matches.json"),
        candidate_terms=_candidate_terms,
        search_term=_search_term,
        match_result=_match_result,
        doc_id=_doc_id,
        doc_title=_doc_title,
        extra_fields=_extra_fields,
        checkpoint_every=50,
        max_matches_per_device=cfg.max_matches_per_device,
        build_source_url=_build_source_url,
        download=_download,
        classify=_classify,
        s3_key_for=_s3_key_for,
        classification_method=cfg.classification_method,
        default_s3_prefix=cfg.default_s3_prefix,
    )


MICRO_TECH_GENERIC_TOKENS = frozenset({
    "the", "system", "systems", "device", "single", "use", "disposable",
    "digital", "kit", "pb", "tm", "of", "with", "for",
})

VENDORS = [
    WordPressRestConfig(
        name="baylis_medtech",
        oem_ids=[8241],
        media_url="https://baylismedtech.com/wp-json/wp/v2/media",
        per_page=20,
        candidate_strategy="raw_fields",
        term_fields=("model_number", "model_name"),
        confidence_rule="always_high",
        max_matches_per_device=10,
        default_s3_prefix="baylis_medtech",
        classification_method="baylis_medtech_wp_media_search",
    ),
    WordPressRestConfig(
        name="micro_tech",
        oem_ids=[1448],
        media_url="https://us.mtmed.com/wp-json/wp/v2/media",
        per_page=20,
        candidate_strategy="leading_words",
        generic_tokens=MICRO_TECH_GENERIC_TOKENS,
        leading_word_count=2,
        min_single_word_len=4,
        confidence_rule="identifier_gated",
        match_min_term_len=4,
        max_matches_per_device=5,
        default_s3_prefix="micro_tech",
        classification_method="micro_tech_wp_media_search",
    ),
    # Owen Mumford Limited (oem_id 8480) -- discovered live 2026-08-20
    # starting from www.owenmumford.com/resources/, which links straight to
    # a plain, unauthenticated wp/v2/media search on a separate headless-WP
    # API host, api.owenmumford.com (the site's own asset host --
    # `www.owenmumford.com`'s marketing pages are served from a different
    # front end than the WP backend that actually holds the media library).
    # Confirmed live: `source_url` on this host comes back *relative*
    # ("/wp-content/uploads/...", not an absolute URL like Baylis/
    # Micro-Tech's), hence `media_base_url` above. Real-document check
    # (2026-08-20): searching 3 catalog model_names directly --
    # "Neuropen" (4 hits: brochures + a real "Instructions for Use" PDF),
    # "Amielle" (4 hits: brochures/sell sheets), "Unistik Pro"/"Unistik
    # Touch"/"Unistik 3" (multiple real, title-matching Unistik-family
    # brochures/IFUs) -- all on-target, not generic marketing pages. Raw
    # model_number values ("AT 1644", "AN3810", ...) return nothing (not
    # indexed as searchable text, confirmed live), same "SKU doesn't
    # search, marketing name does" shape as several other WP vendors here
    # -- model_name goes first. "Unistik"/"Neuropen" alone are the bare
    # catalog model_name for one specific device row each but are also
    # generic family words shared by many sibling products' documents, so
    # `identifier_gated` (numbered/lettered terms high, bare family-word
    # hits medium) is used, same reasoning as Micro-Tech.
    WordPressRestConfig(
        name="owen_mumford",
        oem_ids=[8480],
        media_url="https://api.owenmumford.com/wp-json/wp/v2/media",
        media_base_url="https://api.owenmumford.com",
        per_page=20,
        candidate_strategy="raw_fields",
        term_fields=("model_name", "model_number"),
        confidence_rule="identifier_gated",
        match_min_term_len=4,
        max_matches_per_device=5,
        default_s3_prefix="owen_mumford",
        classification_method="owen_mumford_wp_media_search",
    ),
]

PROFILES = {cfg.name: build_profile(cfg) for cfg in VENDORS}
