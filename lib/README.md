# Bundled libraries

These packages are copied from the catalogue-data pipeline that the search was built on.
They are bundled here so MedEquiDocSearch runs on its own. `docsearch/matching.py` adds them to
`sys.path`, so nothing needs installing.

| Path | Used by the search for |
|---|---|
| `images_documents/images_documents/profiles/` | ~650 vendor profiles (Tier 1 API, Tier 2 crawl, WordPress REST batches) |
| `images_documents/images_documents/oem_api_profile.py`, `oem_crawl_profile.py` | Profile shapes and the shared `PROFILES` registry |
| `images_documents/images_documents/classification.py` | Deciding whether a link is a real document, and its type |
| `images_documents/images_documents/discovery/` | Product-page link extraction, sitemap fetching |
| `images_documents/oem_domain/document_search.py` | DuckDuckGo Lite `filetype:pdf` search |
| `common/common/` | Shared config and web helpers |
| `cost/cost/` | Matching/scoring helpers imported by the libraries above |
| `platform_approach/platforms/wordpress_rest.py` | Generic WordPress REST engine behind the WordPress batch profiles |

The folder layout (`lib/<package>/<package>/`) matches the original project, so the libraries'
internal relative paths keep working. Some modules (database access, S3 upload, batch pipelines)
are not used by the search. They are kept so the profile modules import unchanged.

Local change: `common/common/config.py` no longer requires `DB_PASSWORD`, because the search never
connects to a database.
