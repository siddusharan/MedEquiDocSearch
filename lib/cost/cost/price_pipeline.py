"""
Batch price-scrape orchestrator.

Ties together:
  db.fetch_devices_needing_price  ->  discovery.distributors (Tier A)
  ->  discovery.web (Tier B, fallback)  ->  matching.scoring.score_match
  ->  db.upsert_price

Nothing here writes to device_details.cost. Every result lands in the
staging table with a confidence band for later review/promotion -- see
../../docs/PRODUCTION_PLAN.md section 10 for the human-gated promotion step.
"""
import time

from common.db import get_connection
from common.discovery.distributors import search_distributors
from common.text_match import normalize_text

from . import config, db
from .discovery.web import find_priced_candidates
from .matching.corpus import match_device_against_corpus
from .matching.scoring import score_match, confidence_band

# model_name / model_number values that carry no search signal.
JUNK_TOKENS = {"", "n/a", "na", "none", "null", "-", ".", "1", "01", "0"}


def is_junk(value):
    return (value or "").strip().lower() in JUNK_TOKENS


def build_queries(oem_name, model_name, model_number):
    """
    Produce an ordered list of query strings to try, best/most-specific
    first. Every variant is tried and the results unioned (see
    gather_candidates()) -- none of them are skipped once an earlier one
    returns something.

    Catalog fields are messy: model_name is sometimes the product/brand
    ('Stat-A-Dyne Wrist'), sometimes generic or junk ('N/A', or the OEM's
    own name); model_number is sometimes a real part number ('80710') and
    sometimes noise ('1'). We try a few sensible combinations.
    """
    # normalize_text strips ®/™/* -- raw catalog strings like "NexxZr® T"
    # or "Aerochamber Plus® Flow-Vu®" otherwise go to the search engine
    # verbatim, and a trademark glyph in the middle of a query term is
    # dead weight at best and a zero-result query at worst.
    name = "" if is_junk(model_name) else normalize_text(model_name.strip())
    number = "" if is_junk(model_number) else normalize_text(model_number.strip())
    oem_first = (oem_name or "").split()[0] if oem_name else ""

    queries = []

    def add(q):
        q = " ".join(q.split())  # collapse whitespace
        if q and q not in queries:
            queries.append(q)

    # Some catalog rows repeat the same text in both model_name and
    # model_number -- "{name} {number}" would then just double the same
    # string in one query, which is redundant and not what "combine name
    # and number" is meant to produce.
    if name and number and name.lower() != number.lower():
        add(f"{name} {number}")
    if name:
        add(name)
        add(f"{oem_first} {name}")
    if number:
        add(f"{oem_first} {number}")
    if not queries and oem_name:
        add(oem_name)
    return queries


def best_candidate(oem_name, model_name, model_number, candidates, device_category=None):
    """Score every candidate; return (best_candidate, score, band, reasons) or None."""
    best = None
    for c in candidates:
        # Fold the store's vendor and sku fields into the title we score
        # against, so scoring's OEM-name bonus can fire when the store
        # labels the listing with the correct manufacturer, and so an
        # exact catalog model_number that matches the store's own SKU
        # (already extracted by discovery, previously discarded here)
        # earns exact_token_overlap credit like any other token match.
        scoring_title = f"{c['title']} {c['vendor']} {c.get('sku', '')}".strip()
        result = score_match(
            oem_name=oem_name,
            model_name=model_name,
            model_number=model_number,
            candidate_title=scoring_title,
            candidate_url=c["url"],
            device_category=device_category,
        )
        if best is None or result["score"] > best[1]:
            best = (c, result["score"], confidence_band(result["score"]), result["reasons"])
    return best


def _dedupe_by_url(candidate_lists):
    """Merge candidate lists, deduped by product URL (falling back to
    domain+title for candidates with no URL). Preserves first-seen order."""
    merged = []
    seen = set()
    for candidates in candidate_lists:
        for c in candidates:
            key = c.get("url") or (c.get("domain"), c.get("title"))
            if key not in seen:
                seen.add(key)
                merged.append(c)
    return merged


def gather_candidates(conn, oem_name, model_name, model_number, queries, use_web,
                       device_category=None, use_corpus=True, use_live=True):
    """
    Corpus-first, then two-tier live discovery.

    The corpus (catalog.oem_catalog_cache, source_type='distributor' --
    crawled once by scripts/build_corpus.py) is checked before any live
    network call: an exact SKU match or a strong trigram+fuzzy match there
    is free (a local SQL query, no HTTP) and at least as trustworthy as a
    live Tier A hit would be, since it's scored by the same score_match.
    A high/medium corpus hit short-circuits the whole live path -- that's
    the point of crawling once instead of searching per device. A corpus
    miss or weak (low-confidence) hit falls through to live Tier A/B
    exactly as before, with the weak corpus candidate folded into the
    union so it can still win if nothing better turns up live.

    use_live=False skips Tier A/B entirely (no network calls at all) --
    used for a pure corpus-only pass over a large device population where
    live discovery's per-domain throttling (~2.5s/store, see
    common.discovery.distributors) would make the batch take hours. In
    that mode whatever the corpus returned (even a weak/no-band hit) is
    the final answer -- there's nothing else to fall back to, and
    process_device's MIN_ACCEPTABLE_SCORE floor still filters out
    no-real-signal hits before they'd be staged.

    Tier A (Shopify distributors) is fast/free/unlimited, so it always
    runs first among the live tiers. If its best score is weak
    (< TIER_B_TRIGGER) and web search is enabled, Tier B (paced whole-web
    search) candidates are added and scoring chooses among the union.

    Every query variant is tried and unioned in both live tiers --
    stopping at the first variant that returns *anything* would let a
    weak/wrong-product hit on query #1 (e.g. matching a single common
    word) suppress a later, more specific variant that would have found
    the real product.

    Returns (candidates, tier_label).
    """
    corpus_cand = None
    if use_corpus:
        corpus_result = match_device_against_corpus(conn, oem_name, model_name, model_number, device_category)
        if corpus_result is not None:
            cand, score, band, reasons, method = corpus_result
            if band in ("high", "medium"):
                return [cand], f"corpus_{method}"
            corpus_cand = cand  # weak hit -- still worth letting compete below

    if not use_live:
        return ([corpus_cand], "corpus_weak") if corpus_cand is not None else ([], "none")

    # Tier A -- union across all variants
    a_cands = _dedupe_by_url(search_distributors(q) for q in queries)
    if corpus_cand is not None:
        a_cands = a_cands + [corpus_cand]

    a_best = (best_candidate(oem_name, model_name, model_number, a_cands, device_category)
              if a_cands else None)
    if a_best and a_best[1] >= config.TIER_B_TRIGGER:
        return a_cands, "A"

    if not use_web:
        return a_cands, ("A" if a_cands else "none")

    # Tier B (only when A was empty or weak) -- union across all variants
    b_cands = _dedupe_by_url(find_priced_candidates(q) for q in queries)

    union = a_cands + b_cands
    if not union:
        return [], "none"
    if not a_cands:
        return union, "B"
    return union, "A+B"


def process_device(conn, d, use_web, dry_run, stats, tier_hits, seq, use_live=True):
    """Discover + score one device, write a priced or empty staging row.
    Returns True if a price was found."""
    device_category = d.get("device_category")
    queries = build_queries(d["oem_name"], d["model_name"], d["model_number"])
    # Every variant is tried now (gather_candidates unions across all of
    # them), so record all of them rather than just the first -- a single
    # recorded query used to misrepresent what was actually searched.
    used_query = "; ".join(queries) if queries else (d["oem_name"] or "")
    candidates, tier = gather_candidates(
        conn, d["oem_name"], d["model_name"], d["model_number"], queries, use_web, device_category,
        use_live=use_live)

    if not candidates:
        stats["no_candidate"] += 1
        if not dry_run:
            db.upsert_price(conn, d["device_id"], d["oem_id"], used_query,
                             None, None, "none", ["no price found"])
            conn.commit()
        print(f"[{seq}] device={d['device_id']} "
              f"'{(d['model_name'] or '')[:26]:26s}' -> EMPTY (no price found)")
        return False

    cand, score, band, reasons = best_candidate(
        d["oem_name"], d["model_name"], d["model_number"], candidates, device_category)

    if score < config.MIN_ACCEPTABLE_SCORE:
        # A candidate was found, but it carries no real product-identity
        # signal (see config.MIN_ACCEPTABLE_SCORE) -- recording it as a
        # priced 'low' row would look like a match was found at all, which
        # is worse than recording nothing. Still note that a (rejected)
        # candidate existed, for diagnosis -- distinct from the
        # "no_candidate" case where discovery returned nothing whatsoever.
        stats["no_candidate"] += 1
        if not dry_run:
            db.upsert_price(conn, d["device_id"], d["oem_id"], used_query, None, None, "none",
                             [f"best candidate scored {score:.1f} < {config.MIN_ACCEPTABLE_SCORE} floor, rejected"])
            conn.commit()
        print(f"[{seq}] device={d['device_id']} "
              f"'{(d['model_name'] or '')[:26]:26s}' -> EMPTY (best candidate scored {score:.1f}, below floor)")
        return False

    stats[band] += 1
    tier_hits[tier] = tier_hits.get(tier, 0) + 1
    if not dry_run:
        db.upsert_price(conn, d["device_id"], d["oem_id"], used_query, cand, score, band, reasons)
        conn.commit()
    print(f"[{seq}] device={d['device_id']} "
          f"'{(d['model_name'] or '')[:26]:26s}' -> ${cand['price']:>8.2f} "
          f"score={score:>5} ({band:<6}) tier={tier:<3} [{cand['domain'][:22]}]")
    return True


def run(limit, oem_id, dry_run, order="random", use_web=True,
        target_found=None, max_processed=4000,
        retry_none=False, reprocess_all=False, staged_before=None):
    """
    Two modes:
      - target_found is None: process exactly `limit` devices (the original
        behavior).
      - target_found = N: keep pulling and processing fresh (not-yet-staged)
        devices until N of them have a price found, or `max_processed`
        devices have been tried, or the catalog runs out. Empties are
        recorded so the loop always advances.
    """
    if target_found is not None and dry_run:
        raise SystemExit("target-found mode must write to DB (remove --dry-run)")

    conn = get_connection()
    stats = {"high": 0, "medium": 0, "low": 0, "no_candidate": 0}
    tier_hits = {}  # populated dynamically -- keys include "A", "B", "A+B",
                    # "corpus_exact_sku", "corpus_trigram"
    found = 0
    processed = 0
    t0 = time.time()

    if target_found is None:
        # -------- fixed-count mode --------
        devices = db.fetch_devices_needing_price(
            conn, limit, oem_id, order,
            retry_none=retry_none, reprocess_all=reprocess_all, staged_before=staged_before)
        print(f"Fetched {len(devices)} devices (limit={limit}, oem={oem_id or 'ALL'}, "
              f"dry_run={dry_run}, web={use_web})\n")
        for i, d in enumerate(devices, 1):
            if process_device(conn, d, use_web, dry_run, stats, tier_hits,
                              f"{i:>3}/{len(devices)}"):
                found += 1
            processed += 1
    else:
        # -------- target-found mode --------
        print(f"Target: {target_found} priced devices "
              f"(max_processed={max_processed}, oem={oem_id or 'ALL'}, "
              f"order={order}, web={use_web})\n")
        chunk_size = 200
        while found < target_found and processed < max_processed:
            devices = db.fetch_devices_needing_price(
                conn, chunk_size, oem_id, order,
                retry_none=retry_none, reprocess_all=reprocess_all, staged_before=staged_before)
            if not devices:
                print("\n(ran out of unstaged devices)")
                break
            for d in devices:
                seq = f"found {found:>3}/{target_found} | tried {processed+1}"
                if process_device(conn, d, use_web, dry_run, stats, tier_hits, seq):
                    found += 1
                processed += 1
                if found >= target_found or processed >= max_processed:
                    break

    elapsed = time.time() - t0
    conn.close()

    hit = stats["high"] + stats["medium"] + stats["low"]
    print("\n" + "=" * 64)
    print(f"BATCH COMPLETE: {processed} devices tried in {elapsed:.1f}s "
          f"({elapsed/processed:.2f}s/device)" if processed else "no devices")
    print(f"  PRICED (found):  {hit}")
    print(f"    high (>=80):   {stats['high']}")
    print(f"    medium (55-79):{stats['medium']}")
    print(f"    low (<55):     {stats['low']}")
    print(f"  empty (no price):{stats['no_candidate']}")
    if processed:
        print(f"  hit rate:        {hit}/{processed} ({100*hit/processed:.1f}%)")
    tier_summary = "  ".join(f"{k}={v}" for k, v in sorted(tier_hits.items()))
    print(f"  tier for chosen price: {tier_summary or '(none)'}")
    print("=" * 64)


def run_by_ids(device_ids, dry_run, use_web=True, use_live=True):
    """
    Same discover -> score -> stage flow as run(), but for an explicit list
    of device_ids (e.g. a client-supplied device population) instead of a
    DB-side cost/confidence filter -- see db.fetch_devices_by_ids.

    Unlike run()'s target_found mode, every id in device_ids is attempted
    exactly once (no re-pulling, no stopping early), since the population
    here is fixed by the caller rather than sampled from the catalog.

    use_live=False runs corpus-only (no Tier A/B network calls at all --
    see gather_candidates); use_web is then irrelevant.
    """
    conn = get_connection()
    devices = db.fetch_devices_by_ids(conn, device_ids)
    print(f"Fetched {len(devices)}/{len(device_ids)} requested device_ids "
          f"(dry_run={dry_run}, web={use_web}, live={use_live})\n")

    stats = {"high": 0, "medium": 0, "low": 0, "no_candidate": 0}
    tier_hits = {}
    t0 = time.time()
    for i, d in enumerate(devices, 1):
        process_device(conn, d, use_web, dry_run, stats, tier_hits, f"{i:>5}/{len(devices)}",
                        use_live=use_live)
    elapsed = time.time() - t0
    conn.close()

    hit = stats["high"] + stats["medium"] + stats["low"]
    processed = len(devices)
    print("\n" + "=" * 64)
    if processed:
        print(f"BATCH COMPLETE: {processed} devices tried in {elapsed:.1f}s "
              f"({elapsed/processed:.2f}s/device)")
    else:
        print("no devices")
    print(f"  PRICED (found):  {hit}")
    print(f"    high (>=80):   {stats['high']}")
    print(f"    medium (55-79):{stats['medium']}")
    print(f"    low (<55):     {stats['low']}")
    print(f"  empty (no price):{stats['no_candidate']}")
    if processed:
        print(f"  hit rate:        {hit}/{processed} ({100*hit/processed:.1f}%)")
    tier_summary = "  ".join(f"{k}={v}" for k, v in sorted(tier_hits.items()))
    print(f"  tier for chosen price: {tier_summary or '(none)'}")
    print("=" * 64)
