"""
Structured content-extraction helpers for already-fetched HTML. Currently
just photo.py (Phase 1's image extractor: schema.org JSON-LD -> og:image
meta tag -> common product-image CSS selectors, in that priority order).
Never fetches anything itself -- every function here takes HTML/a
response already in hand and returns a candidate, consistent with this
project's "no file download" rule.
"""
