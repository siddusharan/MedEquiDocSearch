"""images_documents-specific configuration. Shared settings (DB_DSN,
SHARED_HTTP_HEADERS, OPENFDA_API_KEY) live in common.config -- this module
only holds constants specific to photo/document discovery.
"""
import os

# Feature flag gating Tier C's oem_catalog_cache read (Approach B, see
# ../README.md "Why it's built this way", Tier C).
# Env-var driven (not a code constant) so it can be flipped without a
# deploy, per the design doc's Final Gate resolution: cache-with-live-
# fallback during rollout, not a hard cutover -- Tier C's existing live
# search/crawl keeps working unchanged for any OEM the cache hasn't been
# populated for yet, whether this flag is on or off.
USE_OEM_CATALOG_CACHE = os.environ.get("USE_OEM_CATALOG_CACHE", "false").lower() == "true"

# Feature flag gating Tier A's distributor-corpus read (pre-crawled
# catalog.oem_catalog_cache source_type='distributor' rows, populated by
# cost/scripts/build_corpus.py, instead of a live per-query
# search_distributors() call). Same off-by-default, cache-with-live-
# fallback rollout philosophy as USE_OEM_CATALOG_CACHE above -- the live
# Tier A call keeps working unchanged regardless of this flag.
USE_DISTRIBUTOR_CORPUS = os.environ.get("USE_DISTRIBUTOR_CORPUS", "false").lower() == "true"
