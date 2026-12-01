"""
Price-specific SQL. get_connection lives in common.db -- this module only
holds the fetch/upsert pair for catalog.device_enrichment_staging's
price_* columns.

Nothing here writes to catalog.device_details.cost directly -- only to
catalog.device_enrichment_staging. Promotion into the production column is
a separate, human-triggered step (not yet built for price -- see
PRODUCTION_PLAN.md section 10).
"""
import psycopg2.extras

from . import config

CURRENCY_HINT_BY_TLD = {
    ".de": "EUR", ".fr": "EUR", ".it": "EUR", ".es": "EUR", ".nl": "EUR",
    ".uk": "GBP", ".ca": "CAD", ".au": "AUD",
}


def upsert_distributor_products(conn, domain, rows):
    """
    Bulk upsert crawled distributor products into
    catalog.oem_catalog_cache (source_type='distributor', oem_id NULL --
    vendor-to-OEM mapping happens at match time, not crawl time). Keyed on
    url via the partial unique index 013 created for distributor rows
    specifically (the pre-existing UNIQUE(oem_id, url) from 011 can't
    dedupe these since oem_id is NULL here).

    `rows` is a list of {url, title, vendor, sku, price, source_domain,
    image_url} dicts, as produced by common.discovery.distributor_catalog
    (image_url added 2026-07-22 so images_documents can match against this
    same corpus -- price-matching itself never reads this column). Returns
    the number of rows written.
    """
    if not rows:
        return 0
    currency = next((v for k, v in CURRENCY_HINT_BY_TLD.items() if domain.endswith(k)), "USD")
    values = [
        (r["url"], r["title"], r["vendor"], r["sku"], r["price"], currency, r["source_domain"],
         r.get("image_url"))
        for r in rows
    ]
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO catalog.oem_catalog_cache
                (url, title, vendor, sku, price, currency, source_domain, image_url, source_type, crawled_at)
            VALUES %s
            ON CONFLICT (url) WHERE source_type = 'distributor' DO UPDATE SET
                title = EXCLUDED.title,
                vendor = EXCLUDED.vendor,
                sku = EXCLUDED.sku,
                price = EXCLUDED.price,
                currency = EXCLUDED.currency,
                source_domain = EXCLUDED.source_domain,
                image_url = EXCLUDED.image_url,
                crawled_at = now()
            """,
            values,
            template="(%s, %s, %s, %s, %s, %s, %s, %s, 'distributor', now())",
        )
    return len(rows)


def fetch_cached_distributor_urls(conn, domain):
    """
    URLs already cached for this distributor domain -- used by the
    deep-crawl fallback (cost/scripts/deep_crawl_distributors.py) to
    compute which sitemap-discovered product handles still need fetching.
    Must stay in sync with how _product_row builds these URLs
    (https://{domain}/products/{handle}) in
    common.discovery.distributor_catalog -- see handle_from_url there.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT url FROM catalog.oem_catalog_cache "
            "WHERE source_type = 'distributor' AND source_domain = %s",
            (domain,),
        )
        return {row[0] for row in cur.fetchall()}


def fetch_devices_needing_price(conn, limit, oem_id=None, order="random",
                                 retry_none=False, reprocess_all=False, staged_before=None):
    """
    Devices still at the placeholder cost, filtered by prior-attempt state.

    order='random' samples across the whole catalog (spreads across many
    OEMs -- the honest way to measure coverage). order='id' walks
    device_id ascending (reproducible/targeted runs, but early ids cluster
    on a few OEMs).

    retry_none=True also includes devices whose prior attempt recorded
    price_confidence = 'none' -- i.e. re-open the ones nothing was found
    for.

    reprocess_all=True drops the confidence filter entirely -- every
    still-placeholder-cost device is eligible again, regardless of what
    band a prior run recorded. This exists for cleaning up rows scored by
    an older, buggier scorer version (e.g. the 2026-07-21
    category-corroboration fix): upsert_price is an UPSERT, so
    reprocessing an already-staged device safely overwrites its row with
    the new result rather than duplicating it. Implies retry_none (a
    superset of it).

    staged_before: only meaningful alongside reprocess_all=True. Restricts
    the reopened set to devices that already *have* a staging row whose
    extracted_at predates this timestamp -- i.e. exactly the devices an
    earlier, since-fixed scorer run touched, so a reprocess run doesn't
    also sweep in never-attempted devices it happens to walk past.
    Deliberately s.extracted_at IS NOT NULL, not IS NULL: a NULL
    extracted_at means no staging row exists at all ("never attempted"),
    not "old".

    Both flags default off so a normal batch run stays cheap and doesn't
    re-score devices already confirmed under the current scorer.
    """
    if reprocess_all:
        confidence_filter = "TRUE"
        if staged_before is not None:
            confidence_filter = "(s.extracted_at IS NOT NULL AND s.extracted_at < %s)"
    elif retry_none:
        confidence_filter = "(s.price_confidence IS NULL OR s.price_confidence = 'none')"
    else:
        confidence_filter = "(s.price_confidence IS NULL)"
    where = ["d.cost = %s", confidence_filter]
    params = [config.PLACEHOLDER_COST]
    if reprocess_all and staged_before is not None:
        params.append(staged_before)
    if oem_id is not None:
        where.append("d.oem_id = %s")
        params.append(oem_id)
    params.append(limit)
    order_sql = "random()" if order == "random" else "d.device_id"
    sql = f"""
        SELECT d.device_id, d.model_name, d.model_number, d.oem_id, o.oem_name,
               c.device_category
        FROM catalog.device_details d
        JOIN catalog.oem_details o ON o.oem_id = d.oem_id
        LEFT JOIN catalog.device_enrichment_staging s ON s.device_id = d.device_id
        LEFT JOIN catalog.device_category c ON c.device_category_id = d.device_category_id
        WHERE {' AND '.join(where)}
        ORDER BY {order_sql}
        LIMIT %s
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_devices_by_ids(conn, device_ids):
    """
    Same row shape as fetch_devices_needing_price, but for an explicit,
    externally-supplied set of device_ids instead of a DB-side
    cost/confidence filter -- used when the target population is defined
    by an outside source (e.g. a GMDN-category-matched device list from a
    client spreadsheet) rather than "every still-placeholder-cost device
    in the catalog". No cost or prior-staging filter is applied here: the
    caller decides which ids to pass, and process_device's upsert_price
    call safely overwrites any existing staging row for a re-run.

    Returns rows in no particular order; empty list if device_ids is empty
    (skips the query -- psycopg2's ANY(%s) with an empty list still works,
    but there's no point round-tripping for nothing).
    """
    if not device_ids:
        return []
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT d.device_id, d.model_name, d.model_number, d.oem_id, o.oem_name,
                   c.device_category
            FROM catalog.device_details d
            JOIN catalog.oem_details o ON o.oem_id = d.oem_id
            LEFT JOIN catalog.device_category c ON c.device_category_id = d.device_category_id
            WHERE d.device_id = ANY(%s)
            """,
            (list(device_ids),),
        )
        return cur.fetchall()


def upsert_price(conn, device_id, oem_id, query, candidate, score, band, reasons):
    """
    Write (or overwrite) only the price_* columns for this device's row --
    contact_* columns, if already populated, are left untouched. `candidate`
    is None for an explicit empty result (searched, nothing found).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO catalog.device_enrichment_staging
                (device_id, oem_id, price_search_query, price_source_url,
                 price_candidate_title, matched_price, price_match_score,
                 price_confidence, price_match_reasons, extracted_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (device_id) DO UPDATE SET
                price_search_query = EXCLUDED.price_search_query,
                price_source_url = EXCLUDED.price_source_url,
                price_candidate_title = EXCLUDED.price_candidate_title,
                matched_price = EXCLUDED.matched_price,
                price_match_score = EXCLUDED.price_match_score,
                price_confidence = EXCLUDED.price_confidence,
                price_match_reasons = EXCLUDED.price_match_reasons,
                extracted_at = now()
            RETURNING staging_id
            """,
            (
                device_id, oem_id, query,
                candidate["url"] if candidate else None,
                candidate["title"] if candidate else None,
                candidate["price"] if candidate else None,
                score, band, "; ".join(reasons) if reasons else None,
            ),
        )
        return cur.fetchone()[0]
