"""
Offline matching against the crawled distributor corpus
(catalog.oem_catalog_cache, source_type='distributor' -- see
common/discovery/distributor_catalog.py for the crawl and
scripts/build_corpus.py for the batch job that populates it).

Two stages, cheapest/most-certain first:

  1. Exact SKU match -- catalog model_number normalized (lowercase,
     alnum-only) equals a crawled product's sku, normalized the same way.
     Deterministic key equality, not fuzzy string distance -- this is the
     highest-confidence signal available and is reported as such.

  2. Trigram shortlist + the existing fuzzy scorer -- same shape as
     images_documents/discovery/oem_catalog_match.py's cache matcher:
     a `pg_trgm` similarity pre-filter narrows ~hundreds-of-thousands of
     rows down to a short candidate list, then cost.matching.scoring.
     score_match (unchanged) picks the best, with the normal high/medium/
     low bands and hard-caps.

Returns candidates shaped like common.discovery.distributors output
({title, price, url, vendor, sku, domain}) plus a score/band/reasons, so
the pipeline can treat a corpus hit the same as a live Tier A/B one.
"""
import re

import psycopg2.extras

from .scoring import confidence_band, score_match

SKU_NORM_RE = re.compile(r"[^a-z0-9]")
MIN_SKU_LEN = 4  # shorter normalized SKUs (e.g. "1", "t4") are too likely to collide
SHORTLIST_SIZE = 15
MIN_TRIGRAM_SIMILARITY = 0.2


def _normalize_sku(text):
    return SKU_NORM_RE.sub("", (text or "").lower())


def _row_to_candidate(row):
    return {
        "title": row["title"] or "",
        "price": float(row["price"]) if row["price"] is not None else None,
        "url": row["url"],
        "vendor": row["vendor"] or "",
        "sku": row["sku"] or "",
        "domain": row["source_domain"] or "",
    }


def match_exact_sku(conn, model_number):
    """
    Stage 1: deterministic key match. Returns a candidate dict (see
    _row_to_candidate) or None. Does not itself decide a confidence band
    -- the caller assigns one, since "the keys are equal" is stronger
    evidence than anything score_match measures, but a caller may still
    want to sanity-check the surrounding fields.
    """
    norm = _normalize_sku(model_number)
    if len(norm) < MIN_SKU_LEN:
        return None
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT url, title, vendor, sku, price, source_domain
            FROM catalog.oem_catalog_cache
            WHERE source_type = 'distributor'
              AND price IS NOT NULL
              AND lower(regexp_replace(sku, '[^a-zA-Z0-9]', '', 'g')) = %s
            LIMIT 1
            """,
            (norm,),
        )
        row = cur.fetchone()
    return _row_to_candidate(row) if row else None


def match_trigram_shortlist(conn, oem_name, model_name, model_number, candidate_url_for_scoring=None,
                             device_category=None, shortlist_size=SHORTLIST_SIZE):
    """
    Stage 2: pg_trgm-prefiltered fuzzy match. Returns
    (candidate, score, band, reasons) or None -- same shape best_candidate
    in price_pipeline.py already returns for a live candidate list, so the
    caller doesn't need to special-case a corpus hit.
    """
    query_text = (model_name or "").lower()
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        # `similarity(a, b) >= threshold` as a plain function call is not
        # index-recognized by Postgres -- only the `%` operator (gated by
        # the session's pg_trgm.similarity_threshold GUC) can use
        # ix_oem_catalog_cache_title_trgm. Written as a function call, this
        # was a full parallel seq scan of ~680K rows per call (~1.4s each,
        # confirmed via EXPLAIN ANALYZE 2026-09-30) -- at any real batch
        # size that dwarfs the whole point of a "free, no-network" corpus
        # lookup. Rewritten to use `%`, ~3x faster (bitmap index scan).
        cur.execute("SET pg_trgm.similarity_threshold = %s", (MIN_TRIGRAM_SIMILARITY,))
        cur.execute(
            """
            SELECT url, title, vendor, sku, price, source_domain,
                   similarity(lower(coalesce(title, '')), %s) AS sim
            FROM catalog.oem_catalog_cache
            WHERE source_type = 'distributor'
              AND price IS NOT NULL
              AND lower(coalesce(title, '')) %% %s
            ORDER BY sim DESC
            LIMIT %s
            """,
            (query_text, query_text, shortlist_size),
        )
        rows = cur.fetchall()

    best = None
    for row in rows:
        cand = _row_to_candidate(row)
        scoring_title = f"{cand['title']} {cand['vendor']} {cand['sku']}".strip()
        result = score_match(
            oem_name=oem_name,
            model_name=model_name,
            model_number=model_number,
            candidate_title=scoring_title,
            candidate_url=cand["url"],
            device_category=device_category,
        )
        if best is None or result["score"] > best[1]:
            best = (cand, result["score"], confidence_band(result["score"]), result["reasons"])
    return best


def match_device_against_corpus(conn, oem_name, model_name, model_number, device_category=None):
    """
    Full two-stage lookup for one device. Returns (candidate, score, band,
    reasons, method) or None if the corpus has nothing usable. method is
    "exact_sku" or "trigram", so callers/diagnostics can tell which stage
    produced the result.
    """
    exact = match_exact_sku(conn, model_number)
    if exact is not None:
        reasons = [f"exact_sku_match sku={exact['sku']!r} model_number={model_number!r}"]
        return exact, 95.0, "high", reasons, "exact_sku"

    shortlisted = match_trigram_shortlist(conn, oem_name, model_name, model_number, device_category=device_category)
    if shortlisted is not None:
        cand, score, band, reasons = shortlisted
        return cand, score, band, reasons, "trigram"

    return None
