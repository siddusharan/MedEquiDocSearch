"""Shared core for the cost/address/images_documents catalog enrichment tools.

Config, DB connection, HTTP rate-limit throttling, fuzzy-match text
primitives, and shared discovery helpers live here so the three tools don't
each carry their own copy. See ../README.md.
"""
