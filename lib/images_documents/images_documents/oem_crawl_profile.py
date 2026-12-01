"""
Declarative shape for "vendor has no JSON search API, so its documents
have to be found by crawling its own site" pipelines (the Grason-Stadler
shape, Tier 2) -- one `OemCrawlProfile` per vendor, consumed by the
generic Tier 2 Stage 1 engine (oem_crawl_search.py) and the same shared
Stage 2 engine (oem_api_pipeline.py) Tier 1 already uses. Concrete
profiles live under profiles/ (profiles/grason_stadler.py).

Shaped differently from OemApiProfile (oem_api_profile.py) because the
underlying problem really is different: there's no per-query search to
call, so there's nothing to search *for* per device/term. Instead the
whole site is crawled **once** up front (`discover_candidates`) and every
device is matched locally against that one candidate list -- closer to
how this project's own Tier C `oem_catalog_cache` crawl-once pattern
already works than to Tier 1's per-term API walk.

The Stage 2 fields below are intentionally byte-identical in name and
meaning to OemApiProfile's Stage 2 fields (not inherited from a shared
base class -- dataclass field-ordering rules make required-then-optional
inheritance awkward across two different Stage 1 shapes, and duplicating
~8 field declarations is a small, honest price for two independently
readable dataclasses). oem_api_pipeline.process_match/run_pipeline are
duck-typed against these field names, so they work unmodified on a
profile of either tier.
"""
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class OemCrawlProfile:
    name: str  # e.g. "grason_stadler" -- the --profile CLI value

    # --- Stage 1 (verify matches) ---
    oem_ids: list  # default oem_id scope when --oem isn't passed
    out_path: str  # where confirmed matches are written/read (repo-root, committed)
    discover_candidates: Callable  # (session) -> Iterator[dict] -- owns this vendor's whole crawl, called once
    match_candidate: Callable  # (device, candidate_dict) -> (field, value) | None
    doc_id: Callable  # (candidate_dict) -> hashable id, for dedup
    doc_title: Callable  # (candidate_dict) -> str, for title-based dedup
    extra_fields: Callable  # (candidate_dict) -> dict of vendor-specific fields to keep on the match record
    checkpoint_every: int = 50  # tested-device cadence for periodic checkpoint flush
    max_matches_per_device: int = 10

    # --- Stage 2 (download / scan / upload) -- same contract as OemApiProfile ---
    build_source_url: Optional[Callable] = None  # (match) -> the permanent reference URL to stage
    download: Optional[Callable] = None  # (match, session) -> bytes | None
    classify: Optional[Callable] = None  # (match) -> asset_type str
    s3_key_for: Optional[Callable] = None  # (match) -> key *within* the s3 prefix
    classification_method: str = ""  # stored on catalog.device_asset_staging.classification_method
    default_s3_prefix: str = ""

    # --- Tier 3: reference-only override (same contract as OemApiProfile) ---
    reference_only: bool = False
    build_reference_url: Optional[Callable] = None  # (match) -> str
