"""
Tier A cache path: match a device against the pre-crawled distributor
corpus (catalog.oem_catalog_cache, source_type='distributor') instead of
a live per-query Shopify suggest.json call (common.discovery.distributors
.search_distributors). Same two-stage shape as oem_catalog_match.py's
OEM-site cache path (SQL shortlist -> cost.matching.scoring.score_match on
the shortlist), but unscoped by oem_id -- distributor rows aren't tied to
a single OEM at crawl time (see common/sql/013's rationale) -- and with an
added exact-normalized-SKU lookup alongside the fuzzy trigram shortlist,
reusing the same index (ix_oem_catalog_cache_sku_norm) cost/'s own price
matching already relies on: an exact SKU hit is much stronger identity
evidence than fuzzy title similarity can ever be, but isn't blindly
trusted on its own here either -- it still goes through score_match like
every other candidate, since a short/generic part number could coincide
across unrelated products.

Populated by common.discovery.distributor_catalog.crawl_all_stores +
cost.db.upsert_distributor_products via cost/scripts/build_corpus.py.
"""
import re

import psycopg2.extras

from cost.matching.scoring import confidence_band, score_match

SHORTLIST_SIZE = 10
MIN_TITLE_SIMILARITY = 0.15


def _normalize_sku(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def match_device_against_distributor_corpus(conn, oem_name, model_name, model_number,
                                             device_category=None):
    """
    Returns the same candidate-dict shape as
    oem_catalog_match.match_device_against_cache, or None if nothing in
    the corpus clears the similarity floor (or matches by exact SKU) and
    has an image.
    """
    query_text = (model_name or "").lower()
    candidates = {}
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT cache_id, url, title, vendor, sku, image_url,
                   similarity(lower(coalesce(title, '') || ' ' || coalesce(vendor, '')), %s) AS sim
            FROM catalog.oem_catalog_cache
            WHERE source_type = 'distributor'
              AND image_url IS NOT NULL
              AND similarity(lower(coalesce(title, '') || ' ' || coalesce(vendor, '')), %s) >= %s
            ORDER BY sim DESC
            LIMIT %s
            """,
            (query_text, query_text, MIN_TITLE_SIMILARITY, SHORTLIST_SIZE),
        )
        for row in cur.fetchall():
            candidates[row["cache_id"]] = row

        normalized_sku = _normalize_sku(model_number)
        if normalized_sku:
            cur.execute(
                """
                SELECT cache_id, url, title, vendor, sku, image_url
                FROM catalog.oem_catalog_cache
                WHERE source_type = 'distributor'
                  AND image_url IS NOT NULL
                  AND lower(regexp_replace(sku, '[^a-zA-Z0-9]', '', 'g')) = %s
                LIMIT %s
                """,
                (normalized_sku, SHORTLIST_SIZE),
            )
            for row in cur.fetchall():
                candidates.setdefault(row["cache_id"], row)

    best = None
    for row in candidates.values():
        scoring_title = f"{row['title'] or ''} {row['vendor'] or ''}".strip()
        result = score_match(
            oem_name=oem_name, model_name=model_name, model_number=model_number,
            candidate_title=scoring_title, candidate_url=row["url"],
            device_category=device_category,
        )
        if best is None or result["score"] > best["score"]:
            best = {
                "cache_id": row["cache_id"], "image_url": row["image_url"],
                "method": "distributor_corpus", "score": result["score"],
                "band": confidence_band(result["score"]), "reasons": result["reasons"],
                "link_text": row["title"] or row["vendor"], "found_on_url": row["url"],
            }
    return best
