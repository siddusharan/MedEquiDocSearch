"""
Declarative shape for "vendor exposes a structured JSON document-search
API" pipelines (the Baxter/Siemens shape, Tier 1) -- one `OemApiProfile`
per vendor, consumed by the generic Tier 1 Stage 1 engine
(oem_api_search.py) and the shared Stage 2 engine (oem_api_pipeline.py).
Concrete profiles live under profiles/ (profiles/baxter.py,
profiles/siemens.py).

Deliberately NOT fully declarative: real vendor APIs genuinely differ in
pagination math and response field names (Baxter's `page` param overlaps
its own result windows by design; Siemens' doesn't), so `search_term` and
`match_result` are hook callables that each own their vendor's full
search-and-match walk, rather than being forced into one shared pagination
formula that would either misrepresent one vendor's real API shape or
grow enough special-casing to defeat the point of sharing it. Everything
else genuinely is uniform across vendors and is a plain field.

Tier 2 (no JSON API, HTML crawl instead -- the Grason-Stadler shape) uses
the structurally different `OemCrawlProfile` (oem_crawl_profile.py)
instead of this class for Stage 1, but both share the exact same Stage 2
fields below (duck-typed, not inherited -- see that module's docstring
for why), so oem_api_pipeline.process_match/run_pipeline work unmodified
on either tier's profile.
"""
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class OemApiProfile:
    name: str  # e.g. "baxter" -- the --profile CLI value

    # --- Stage 1 (verify matches) ---
    oem_ids: list  # default oem_id scope when --oem isn't passed
    out_path: str  # where confirmed matches are written/read (repo-root, committed)
    search_term: Callable  # (session, term) -> Iterator[dict] -- owns this vendor's pagination
    match_result: Callable  # (norm_term, result_dict, term=None) -> (field, value) | (field, value, confidence) | None
                            # `term` is the raw, un-normalized search term (word boundaries intact) --
                            # only needed by a profile doing its own tokenization (e.g. a family-token
                            # fallback); most profiles can ignore it and use norm_term as before.
    doc_id: Callable  # (result_dict) -> hashable id, for cross-page/term dedup
    doc_title: Callable  # (result_dict) -> str, for title-based dedup
    extra_fields: Callable  # (result_dict) -> dict of vendor-specific fields to keep on the match record
    checkpoint_every: int = 50  # tested-device cadence for periodic checkpoint flush
    max_matches_per_device: int = 10
    candidate_terms: Optional[Callable] = None  # (model_number, model_name) -> [term, ...]
                                                 # None -> oem_api_search's own identifier-gated default
                                                 # (Baxter/Siemens shape). Override when a vendor's useful
                                                 # search term isn't the raw catalog field verbatim (e.g.
                                                 # Philips: strip model_name down to its family word first
                                                 # -- see profiles/philips.py for why).

    # --- Stage 2 (download / scan / upload) ---
    build_source_url: Optional[Callable] = None  # (match) -> the permanent reference URL to stage
    download: Optional[Callable] = None  # (match, session) -> bytes | None
    classify: Optional[Callable] = None  # (match) -> asset_type str
    s3_key_for: Optional[Callable] = None  # (match) -> key *within* the s3 prefix, e.g. "12345.pdf"
    classification_method: str = ""  # stored on catalog.device_asset_staging.classification_method
    default_s3_prefix: str = ""

    # --- Tier 3: reference-only override (any vendor can opt in) ---
    # When a vendor's search/discovery works fine but its real download is
    # bot-gated (e.g. GE Healthcare's CAPTCHA-shaped PDF endpoint -- see
    # scripts/cache_ge_docportal.py's stable_reference_url() for the
    # worked example this generalizes), set reference_only=True and
    # supply build_reference_url. process_match() then skips download/
    # scan/upload entirely and stages build_reference_url(match) as the
    # source_url instead -- a stable, human-clickable link, never a file.
    reference_only: bool = False
    build_reference_url: Optional[Callable] = None  # (match) -> str


PROFILES: dict = {}


def get_profile(name):
    try:
        return PROFILES[name]
    except KeyError:
        raise RuntimeError(
            f"Unknown OEM API profile {name!r}. Available: {sorted(PROFILES)}. "
            f"Profiles register themselves on import of images_documents.profiles."
        )
