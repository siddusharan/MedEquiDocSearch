"""
Fallback (no-profile) discovery modules -- the tier beneath profiles/'s
hand-researched Tier 1/2/3 recipes. Everything here runs against any OEM
with a resolved domain, with no per-vendor research required, and never
downloads a file. See ../../PIPELINE_ARCHITECTURE.md's "Fallback" tier
for how these compose: document_crawl.py (Phase 2, robots.txt sitemap),
product_page_documents.py (Phase 2b, scan already-cached product pages),
resource_hub_documents.py (Phase 2c, follow a page's own doc-hub links).
Also home to the Tier C candidate-discovery modules used by the photo
pipeline (oem_catalog_crawl.py, oem_catalog_match.py, oem_photo_sites.py)
and the distributor corpus matcher (distributor_corpus_match.py) and
device/OEM document router (document_match.py) shared by all of the above.
"""
