"""
Asset-specific SQL. get_connection lives in common.db -- this module holds
the fetch/upsert pair for catalog.device_asset_staging, plus the
oem_catalog_cache pair for Approach B's crawl-once architecture (see
../README.md "Why it's built this way", Tier C).

Nothing here writes to any production column -- there isn't one yet for
assets (unlike cost -> device_details.cost and address -> oem_details.*).
Rows just sit in the staging table, reviewed/approved, until the team
decides on a real destination. See sql/009_create_device_asset_staging.sql.
"""
import psycopg2.extras


def fetch_devices_needing_asset(conn, limit, oem_id=None, order="random", asset_types=None,
                                 reprocess_none=False, exclude_device_ids=(), require_scout=False):
    """
    Devices with no attempt recorded yet for at least one of `asset_types`
    (default: every type this tool can currently produce -- Photo/Drawing
    in Phase 1). "No attempt" means no device_asset_staging row for that
    device+asset_type combination at all -- unlike price/contact, there's
    no single confidence column to check per device, since a device can
    have multiple asset rows (one per type, and potentially more than one
    Photo). A device already fully covered for the requested types is
    skipped; anything else (never tried, or only some types tried) is
    eligible again -- Phase 1 only ever asks for Photo/Drawing, so in
    practice this means "has neither a Photo nor a Drawing row yet."

    reprocess_none=True widens this to also include devices that WERE
    already attempted but only ever got an empty ("none" confidence)
    result -- default behavior never re-selects those, since they already
    have a row, so a device the *original* pipeline (before any of the
    Tier A/C cache/corpus additions) staged as empty stays permanently
    invisible to new batch runs otherwise. Never re-attempts a device that
    already has a real (non-"none") hit -- upgrading only ever helps,
    never replaces a confirmed result, same guarantee as
    photo_pipeline.process_device's own Tier C upgrade rule.

    order='random' samples across the whole catalog; order='id' walks
    device_id ascending (reproducible/targeted runs).
    """
    asset_types = asset_types or ["Photo", "Drawing"]
    where = ["d.oem_id IS NOT NULL"]
    params = []
    if oem_id is not None:
        where.append("d.oem_id = %s")
        params.append(oem_id)
    if require_scout:
        where.append("""
            NULLIF(btrim(o.website), '') IS NOT NULL AND EXISTS (
                SELECT 1 FROM catalog.oem_document_scout_results r
                WHERE r.oem_id = o.oem_id AND r.scout_method = 'plain_http'
                  AND NULLIF(btrim(r.bot_gate), '') IS NULL
                  AND (o.updated_dt IS NULL OR r.scouted_dt >= o.updated_dt)
            )
        """)
    if exclude_device_ids:
        where.append("NOT (d.device_id = ANY(%s))")
        params.append(list(exclude_device_ids))
    confidence_clause = "AND s.asset_confidence != 'none'" if reprocess_none else ""
    where.append(f"""
        NOT EXISTS (
            SELECT 1 FROM catalog.device_asset_staging s
            WHERE s.device_id = d.device_id AND s.asset_type = ANY(%s)
            {confidence_clause}
        )
    """)
    params.append(list(asset_types))
    params.append(limit)
    order_sql = "random()" if order == "random" else "d.device_id"
    sql = f"""
        SELECT d.device_id, d.model_name, d.model_number, d.oem_id, o.oem_name,
               o.website, o.contact_company_email, c.device_category
        FROM catalog.device_details d
        JOIN catalog.oem_details o ON o.oem_id = d.oem_id
        LEFT JOIN catalog.device_category c ON c.device_category_id = d.device_category_id
        WHERE {' AND '.join(where)}
        ORDER BY {order_sql}
        LIMIT %s
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def upsert_device_asset(conn, device_id, oem_id, asset_type, source_url, link_text,
                         found_on_url, content_type, content_length,
                         classification_method, confidence, reasons):
    """
    Write (or overwrite) one asset row for this device. `source_url` is
    None for an explicit empty result (searched, nothing found) -- but
    since the UNIQUE constraint is (device_id, source_url) and NULL never
    equals NULL in a unique constraint, a naive upsert would insert a
    fresh row every call that still finds nothing, rather than updating
    one in place (real problem hit live: reprocessing the same devices
    with --reprocess-none piled up a new "none" row on every re-run that
    still found nothing). Clear out any prior empty marker for this
    device+asset_type first -- scoped to `source_url IS NULL` specifically,
    so a real (non-empty) row from a *failed-validation* attempt (source_url
    populated, confidence='none') is untouched; that case already dedupes
    correctly via the existing unique constraint.
    """
    with conn.cursor() as cur:
        if source_url is None:
            cur.execute(
                """
                DELETE FROM catalog.device_asset_staging
                WHERE device_id = %s AND asset_type = %s AND source_url IS NULL
                """,
                (device_id, asset_type),
            )
        cur.execute(
            """
            INSERT INTO catalog.device_asset_staging
                (device_id, oem_id, asset_type, source_url, link_text, found_on_url,
                 content_type, content_length, classification_method,
                 asset_confidence, asset_match_reasons, extracted_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (device_id, source_url) DO UPDATE SET
                asset_type = EXCLUDED.asset_type,
                link_text = EXCLUDED.link_text,
                found_on_url = EXCLUDED.found_on_url,
                content_type = EXCLUDED.content_type,
                content_length = EXCLUDED.content_length,
                classification_method = EXCLUDED.classification_method,
                asset_confidence = EXCLUDED.asset_confidence,
                asset_match_reasons = EXCLUDED.asset_match_reasons,
                extracted_at = now()
            RETURNING staging_id
            """,
            (
                device_id, oem_id, asset_type, source_url, link_text, found_on_url,
                content_type, content_length, classification_method,
                confidence, "; ".join(reasons) if reasons else None,
            ),
        )
        return cur.fetchone()[0]


def upsert_oem_catalog_page(conn, oem_id, url, title, link_text, image_url):
    """
    Write (or overwrite) one crawled page row for this OEM. ON CONFLICT
    (oem_id, url) DO UPDATE -- same pattern as upsert_device_asset above,
    reused rather than reinvented (Eng review, Section 2): a re-crawl of an
    already-cached page updates it in place instead of erroring or
    duplicating. doc_links is intentionally not a parameter yet -- Phase 2
    (11 more document categories) decides its actual structure when it's
    built, not guessed now (see 011_create_oem_catalog_cache.sql).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO catalog.oem_catalog_cache
                (oem_id, url, title, link_text, image_url, crawled_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (oem_id, url) DO UPDATE SET
                title = EXCLUDED.title,
                link_text = EXCLUDED.link_text,
                image_url = EXCLUDED.image_url,
                crawled_at = now()
            RETURNING cache_id
            """,
            (oem_id, url, title, link_text, image_url),
        )
        return cur.fetchone()[0]


def fetch_oems_for_catalog_backfill(conn, limit, oem_id=None, min_devices=100,
                                     order="random", reprocess_all=False):
    """
    OEMs for the oem_catalog_cache backfill -- scoped to the wedge decided
    at the design review's Final Gate (OEMs with >= min_devices devices,
    ~566 today at the default 100 threshold, not the full ~11.7K), since a
    crawl-once investment there pays off across the most devices per OEM.

    Resumability (Eng review Task T10): an OEM already having at least one
    oem_catalog_cache row is treated as "already crawled" and skipped,
    unless reprocess_all is set -- same NOT EXISTS shape as
    fetch_devices_needing_asset's asset_type check above, so a killed and
    re-run backfill doesn't re-crawl OEMs that already succeeded.
    """
    where = ["d.oem_id IS NOT NULL"]
    where_params = []
    if oem_id is not None:
        where.append("o.oem_id = %s")
        where_params.append(oem_id)
    if not reprocess_all:
        where.append("""
            NOT EXISTS (
                SELECT 1 FROM catalog.oem_catalog_cache c WHERE c.oem_id = o.oem_id
            )
        """)
    order_sql = "random()" if order == "random" else "o.oem_id"
    sql = f"""
        SELECT o.oem_id, o.oem_name, o.website, o.contact_company_email, count(d.device_id) AS device_count
        FROM catalog.oem_details o
        JOIN catalog.device_details d ON d.oem_id = o.oem_id
        WHERE {' AND '.join(where)}
        GROUP BY o.oem_id, o.oem_name, o.website, o.contact_company_email
        HAVING count(d.device_id) >= %s
        ORDER BY {order_sql}
        LIMIT %s
    """
    params = [*where_params, min_devices, limit]
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_cached_pages_for_oem(conn, oem_id):
    """
    Every cached page for this OEM (may be empty if the OEM hasn't been
    crawled yet -- callers fall through to live Tier C search/crawl in
    that case, per the design doc's cache-with-live-fallback cutover
    decision, not a hard cache-only cutover).
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT cache_id, url, title, link_text, image_url, crawled_at
            FROM catalog.oem_catalog_cache
            WHERE oem_id = %s
            """,
            (oem_id,),
        )
        return cur.fetchall()


def upsert_oem_catalog_document(conn, oem_id, url, title, document_category):
    """
    Write (or overwrite) one classified document row for this OEM --
    source_type='document' alongside the existing 'oem_site'/'distributor'
    rows (see 015_extend_catalog_cache_for_documents.sql). image_url stays
    NULL: a document row's payload is its own url/title/document_category,
    not a photo. Same ON CONFLICT (oem_id, url) shape as
    upsert_oem_catalog_page -- a re-crawl of an already-cached document URL
    updates it in place.

    The conflict target is the table's plain UNIQUE (oem_id, url) -- not a
    partial index scoped to source_type, unlike the 'distributor' case in
    013_extend_catalog_cache_for_price.sql. That means a URL Phase 1 already
    cached as source_type='oem_site' (e.g. an accidental URL collision
    between a product page and something a document sitemap also lists)
    would otherwise be silently clobbered into a 'document' row here. The
    DO UPDATE ... WHERE guards against that: the update only fires when the
    existing row is not already an 'oem_site' row. When the guard is false,
    Postgres skips the row entirely and RETURNING yields nothing -- so
    fetchone() can be None, meaning the write was a deliberate no-op, not an
    error (see caller in discovery/document_crawl.py, which already ignores
    this function's return value).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO catalog.oem_catalog_cache
                (oem_id, url, title, source_type, document_category, crawled_at)
            VALUES (%s, %s, %s, 'document', %s, now())
            ON CONFLICT (oem_id, url) DO UPDATE SET
                title = EXCLUDED.title,
                source_type = 'document',
                document_category = EXCLUDED.document_category,
                crawled_at = now()
            WHERE catalog.oem_catalog_cache.source_type != 'oem_site'
            RETURNING cache_id
            """,
            (oem_id, url, title, document_category),
        )
        row = cur.fetchone()
        return row[0] if row else None


def fetch_cached_documents_for_oem(conn, oem_id):
    """
    Every classified document row cached for this OEM (source_type=
    'document') -- input to discovery/document_match.py's identifier
    matching. May be empty if crawl_and_cache_oem_documents hasn't run for
    this OEM yet, or found no document-flavored sitemap.
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT cache_id, url, title, document_category
            FROM catalog.oem_catalog_cache
            WHERE oem_id = %s AND source_type = 'document'
            """,
            (oem_id,),
        )
        return cur.fetchall()


def fetch_devices_for_oem(conn, oem_id):
    """
    Every device under this OEM (device_id, model_name, model_number) --
    the identifier-matching input to discovery/document_match.py. Unlike
    fetch_devices_needing_asset, this is not filtered by "already has an
    asset row": document matching needs every device under the OEM checked
    for an identifier hit, regardless of Phase 1 photo/drawing status.
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT device_id, model_name, model_number
            FROM catalog.device_details
            WHERE oem_id = %s
            """,
            (oem_id,),
        )
        return cur.fetchall()


def upsert_oem_document_staging(conn, oem_id, document_category, source_url, title, found_on_url):
    """
    Write (or overwrite) one OEM-level document staging row -- Compliance
    Certificate/Warranty Document (always), or a Calibration Certificate
    that matched zero devices (discovery/document_match.py's OEM-level
    fallback). ON CONFLICT (oem_id, source_url) DO UPDATE, same idempotent-
    upsert shape as upsert_device_asset/upsert_oem_catalog_page.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO catalog.oem_document_staging
                (oem_id, document_category, source_url, title, found_on_url, extracted_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (oem_id, source_url) DO UPDATE SET
                document_category = EXCLUDED.document_category,
                title = EXCLUDED.title,
                found_on_url = EXCLUDED.found_on_url,
                extracted_at = now()
            RETURNING staging_id
            """,
            (oem_id, document_category, source_url, title, found_on_url),
        )
        return cur.fetchone()[0]


def fetch_oem_website_by_id(conn, oem_id):
    """
    The bare `website` column value for a single oem_id, or None if the
    row doesn't exist or has no website on file. Used by
    document_coverage_pipeline.py's multi-source discovery (2026-09-18) to
    look up a family-sibling OEM's own confirmed website -- deliberately a
    live lookup rather than trusting the families xlsx's own cached
    'website_on_file' column, which can be stale relative to the DB.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT website FROM catalog.oem_details WHERE oem_id = %s", (oem_id,))
        row = cur.fetchone()
        return row[0] if row and row[0] else None


def fetch_oems_with_resolved_domain(conn, limit, oem_id=None, order="random", reprocess_all=False):
    """
    OEMs Phase 1's oem_catalog_cache backfill already crawled successfully
    (>=1 source_type='oem_site' row) -- Phase 2 document discovery reuses
    that already-resolved domain (derived from one of those cached URLs)
    instead of re-running Tier 0/Tier 2 domain resolution itself, per the
    design doc's "No new Startpage load, by construction" isolation
    guarantee. `sample_url` is a full cached URL, not a bare domain --
    callers derive the domain via urlparse(row['sample_url']).netloc.

    Resumability: an OEM already having at least one source_type='document'
    row is treated as "already processed" and skipped, unless
    reprocess_all is set -- same NOT EXISTS shape as
    fetch_oems_for_catalog_backfill.
    """
    where = ["c.source_type = 'oem_site'"]
    params = []
    if oem_id is not None:
        where.append("c.oem_id = %s")
        params.append(oem_id)
    if not reprocess_all:
        where.append("""
            NOT EXISTS (
                SELECT 1 FROM catalog.oem_catalog_cache d
                WHERE d.oem_id = c.oem_id AND d.source_type = 'document'
            )
        """)
    outer_order = "random()" if order == "random" else "oem_id"
    sql = f"""
        SELECT oem_id, sample_url
        FROM (
            SELECT DISTINCT ON (c.oem_id) c.oem_id, c.url AS sample_url
            FROM catalog.oem_catalog_cache c
            WHERE {' AND '.join(where)}
            ORDER BY c.oem_id, c.crawled_at DESC
        ) picked
        ORDER BY {outer_order}
        LIMIT %s
    """
    params.append(limit)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_oems_with_unscanned_pages(conn, limit, oem_id=None, order="random", reprocess_all=False):
    """
    OEM ids that have at least one cached product page
    (source_type='oem_site') not yet scanned for outbound document links
    (doc_links IS NULL) -- Phase 2b's own resumability signal, per-page
    rather than per-OEM. Deliberately does NOT reuse Phase 2's
    fetch_oems_with_resolved_domain / its source_type='document' NOT
    EXISTS check: that check means "Phase 2's sitemap crawl already ran
    for this OEM," which is an unrelated fact to "Phase 2b's page scan
    already ran for this OEM" even though both pipelines write
    source_type='document' rows into the same table. Wrapped in a
    subquery before the outer ORDER BY -- Postgres rejects ORDER BY
    random() directly on a SELECT DISTINCT whose select list doesn't
    include it, same shape as fetch_oems_with_resolved_domain.

    reprocess_all=True drops the doc_links IS NULL filter, returning every
    OEM with at least one source_type='oem_site' page regardless of scan
    status -- same override convention as Phase 2's
    fetch_oems_with_resolved_domain.
    """
    where = ["source_type = 'oem_site'"]
    if not reprocess_all:
        where.append("doc_links IS NULL")
    params = []
    if oem_id is not None:
        where.append("oem_id = %s")
        params.append(oem_id)
    outer_order = "random()" if order == "random" else "oem_id"
    sql = f"""
        SELECT oem_id FROM (
            SELECT DISTINCT oem_id
            FROM catalog.oem_catalog_cache
            WHERE {' AND '.join(where)}
        ) picked
        ORDER BY {outer_order}
        LIMIT %s
    """
    params.append(limit)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_unscanned_pages_for_oem(conn, oem_id, reprocess_all=False):
    """
    Every cached product page for this OEM (source_type='oem_site') not
    yet scanned for document links (doc_links IS NULL) -- input to
    discovery/product_page_documents.py's scan_oem_pages_for_documents.

    reprocess_all=True drops the doc_links IS NULL filter, returning every
    source_type='oem_site' page for this OEM regardless of scan status --
    same override convention as Phase 2's fetch_oems_with_resolved_domain.
    """
    where = ["oem_id = %s", "source_type = 'oem_site'"]
    if not reprocess_all:
        where.append("doc_links IS NULL")
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            f"SELECT cache_id, url FROM catalog.oem_catalog_cache WHERE {' AND '.join(where)}",
            (oem_id,),
        )
        return cur.fetchall()


def mark_page_doc_links_scanned(conn, cache_id, doc_links):
    """
    Records that this page has been scanned for document links --
    doc_links is set to a comma-joined string of every document URL found
    (or '' if none), which also doubles as the resumability signal: NULL
    means "not yet scanned," any string (including empty) means "scanned."
    Called regardless of whether the page's own re-fetch succeeded (a
    permanently-broken page URL must not be retried forever) -- same "no
    negative cache, but never re-raise" philosophy as this project's other
    discovery functions.
    """
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE catalog.oem_catalog_cache SET doc_links = %s WHERE cache_id = %s",
            (doc_links, cache_id),
        )
