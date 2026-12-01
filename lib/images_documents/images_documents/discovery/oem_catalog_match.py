"""
Two-stage matching against oem_catalog_cache (Approach B, see
../../README.md "Why it's built this way", Tier C):
a cheap SQL trigram pre-filter (indexed, parameterized -- Eng review
Section 3) narrows an OEM's cached pages to a short candidate list, then
cost.matching.scoring.score_match (the same device-confirmation scoring
Tier A/B already use, unchanged) picks the best from that shortlist. This
is what lets Tier C read from the cache instead of a live per-device
search/crawl.
"""
import psycopg2.extras

from cost.matching.scoring import confidence_band, score_match

SHORTLIST_SIZE = 10

# Minimum pg_trgm title similarity (0-1) a cached page must clear before
# it's even handed to score_match. Without this floor, the shortlist query
# returned its top 10 rows regardless of how dissimilar the title was --
# real false positive found via live measurement: devices with zero real
# connection to any cached page still got scored (and often "matched")
# against whatever ranked highest by sheer luck/shared brand-name words,
# since a same-OEM page always has *some* nonzero trigram overlap with any
# query. 0.15 is intentionally low (title text is often a marketing
# phrase, not the bare model name) -- this only needs to reject the
# genuinely unrelated tail, not act as the real precision gate (that's
# still score_match's job on whatever survives).
MIN_TITLE_SIMILARITY = 0.15


def match_device_against_cache(conn, oem_id, oem_name, model_name, model_number,
                                device_category=None, candidate_url_for_scoring=None):
    """
    Returns the same candidate-dict shape photo_pipeline.py's Tier
    A/B/C already produce (image_url, method, score, band, reasons,
    link_text, found_on_url), or None if the cache is empty for this OEM
    or no cached row has an image at all. `candidate_url_for_scoring`
    lets a caller override the URL score_match sees for its
    oem_domain_match check -- normally unnecessary since a cached page's
    own url already carries that signal, exposed for test/edge-case use.
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT cache_id, url, title, link_text, image_url,
                   similarity(lower(coalesce(title, '')), %s) AS sim
            FROM catalog.oem_catalog_cache
            WHERE oem_id = %s
              AND source_type = 'oem_site'
              AND similarity(lower(coalesce(title, '')), %s) >= %s
            ORDER BY sim DESC
            LIMIT %s
            """,
            ((model_name or "").lower(), oem_id, (model_name or "").lower(),
             MIN_TITLE_SIMILARITY, SHORTLIST_SIZE),
        )
        shortlist = cur.fetchall()

    best = None
    for row in shortlist:
        if not row["image_url"]:
            continue
        scoring_title = row["title"] or row["link_text"] or ""
        candidate_url = candidate_url_for_scoring or row["url"]
        result = score_match(
            oem_name=oem_name, model_name=model_name, model_number=model_number,
            candidate_title=scoring_title, candidate_url=candidate_url,
            device_category=device_category,
        )
        if best is None or result["score"] > best["score"]:
            best = {
                "cache_id": row["cache_id"], "image_url": row["image_url"],
                "method": "oem_catalog_cache", "score": result["score"],
                "band": confidence_band(result["score"]), "reasons": result["reasons"],
                "link_text": row["title"] or row["link_text"], "found_on_url": row["url"],
            }
    return best
