"""
Phase 1 batch orchestrator: equipment photos/drawings.

Ties together:
  db.fetch_devices_needing_asset -> common.discovery.distributors (Tier A,
  reused from cost/ with its image_url field) -> cost.matching.scoring
  (confirms it's the right device before trusting its image) -> extraction.photo
  (Tier B fallback) -> discovery.oem_photo_sites (Tier C: OEM-direct, fires
  on a total miss or a low-confidence A/B hit) -> classification.classify_asset
  -> db.upsert_device_asset

Device-level (like cost/'s price_pipeline, not OEM-level like address/'s
oem_contact_pipeline) since a photo is device-specific: a photo of Model X
isn't a photo of Model Y. Deliberately reuses cost.price_pipeline's
query-building and cost.matching.scoring's device-confirmation scoring
directly rather than reimplementing either -- both problems (build a good
search query from messy catalog fields; confirm a candidate is actually
this device) are identical to price's, just applied to a different payload
field (image_url instead of price).

Security: no file body is ever downloaded here. Candidate image URLs are
validated with an HTTP HEAD request only (content-type/size), never a GET
-- see db.py and ../README.md for why this matters.
"""
import time

import requests

from common import config as common_config
from common.db import get_connection
from common.discovery.distributors import search_distributors
from common.discovery.oem_domain import domain_hint, domain_matches_oem, find_domain_via_search
from common.discovery.web import search_web
from cost.config import MIN_ACCEPTABLE_SCORE, TIER_B_TRIGGER
from cost.matching.scoring import score_match, confidence_band
from cost.price_pipeline import build_queries

from . import config as images_config
from . import db
from .classification import classify_asset, is_junk_image
from .discovery.distributor_corpus_match import match_device_against_distributor_corpus
from .discovery.oem_catalog_match import match_device_against_cache
from .discovery.oem_photo_sites import crawl_catalog_for_photo, search_site_for_photo
from .extraction.photo import extract_image

HEAD_TIMEOUT = 5
MIN_IMAGE_BYTES = 5_000  # a real product photo is essentially never smaller than this;
                          # favicons/tracking pixels routinely are.
HEAD_HEADERS = common_config.SHARED_HTTP_HEADERS


def validate_image_url(url, session=None):
    """
    HEAD-only validation -- never a GET, no file body ever read into this
    process (see module docstring). Returns (ok, content_type, content_length).
    """
    getter = session or requests
    try:
        resp = getter.head(url, headers=HEAD_HEADERS, timeout=HEAD_TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        return False, None, None
    content_type = resp.headers.get("content-type", "").split(";")[0].strip()
    content_length = resp.headers.get("content-length")
    content_length = int(content_length) if content_length and content_length.isdigit() else None
    if resp.status_code != 200:
        return False, content_type, content_length
    if not content_type.startswith("image/"):
        return False, content_type, content_length
    if content_length is not None and content_length < MIN_IMAGE_BYTES:
        return False, content_type, content_length
    return True, content_type, content_length


def best_image_candidate(oem_name, model_name, model_number, candidates, device_category=None):
    """
    Score every Tier A candidate (same device-confirmation scoring as
    price), but only consider ones that actually carry an image_url --
    a candidate can be the right device by title yet have no image field
    populated by the distributor's suggest.json response.
    """
    best = None
    for c in candidates:
        if not c.get("image_url"):
            continue
        scoring_title = f"{c['title']} {c['vendor']}".strip()
        result = score_match(
            oem_name=oem_name, model_name=model_name, model_number=model_number,
            candidate_title=scoring_title, candidate_url=c["url"],
            device_category=device_category,
        )
        if best is None or result["score"] > best[1]:
            best = (c, result["score"], confidence_band(result["score"]), result["reasons"])
    return best


def process_device(conn, d, use_web, dry_run, stats, tier_hits, session, seq, oem_domain_cache):
    """Discover, validate, and classify a Photo/Drawing for one device.
    Writes a found or empty staging row. Returns True if an asset was found.
    `oem_domain_cache` is a caller-owned dict ({oem_id: domain_or_None})
    reused across devices in the same batch run so Tier C's domain
    resolution only happens once per OEM, not once per device."""
    device_category = d.get("device_category")
    queries = build_queries(d["oem_name"], d["model_name"], d["model_number"])

    # Candidate slate mirrors price_pipeline.gather_candidates: Tier A is
    # kept as a fallback even when weak, not discarded the moment Tier B is
    # tried -- a low-confidence Tier A image beats no image at all if Tier B
    # comes back empty. best[] accumulates (image_url, method, score, band,
    # reasons, title, url, tier) tuples; the highest-scoring one wins.
    best = None

    # Tier A cache-with-live-fallback (pre-crawled distributor corpus,
    # gated by USE_DISTRIBUTOR_CORPUS): checked first since it's a cheap
    # SQL-only lookup against catalog.oem_catalog_cache (source_type=
    # 'distributor', populated by cost/scripts/build_corpus.py) -- only
    # skips the live search_distributors() call below when the corpus
    # already found something at least medium confidence, same
    # cache-with-live-fallback rule Tier C's oem_catalog_cache check uses:
    # a cheap, already-available source is trusted enough to skip a
    # slower one, but only once it actually found something good.
    corpus_candidate = None
    if images_config.USE_DISTRIBUTOR_CORPUS:
        corpus_candidate = match_device_against_distributor_corpus(
            conn, d["oem_name"], d["model_name"], d["model_number"], device_category,
        )
        if corpus_candidate and corpus_candidate["band"] != "low":
            best = (corpus_candidate["image_url"], corpus_candidate["method"], corpus_candidate["score"],
                    corpus_candidate["band"], corpus_candidate["reasons"], corpus_candidate["link_text"],
                    corpus_candidate["found_on_url"], "A")

    a_cands = []
    if best is None:
        for q in queries:
            a_cands = search_distributors(q)
            if a_cands:
                break
    a_best = (best_image_candidate(d["oem_name"], d["model_name"], d["model_number"],
                                    a_cands, device_category) if a_cands else None)

    if a_best:
        cand, score, band, reasons = a_best
        live_candidate = (cand["image_url"], "distributor", score, band, reasons, cand["title"], cand["url"], "A")
        if best is None or live_candidate[2] > best[2]:
            best = live_candidate
    elif best is None and corpus_candidate:
        # Corpus found only a low-confidence hit and live search found
        # nothing at all -- still better than nothing (same "low beats
        # none" principle as Tier C).
        best = (corpus_candidate["image_url"], corpus_candidate["method"], corpus_candidate["score"],
                corpus_candidate["band"], corpus_candidate["reasons"], corpus_candidate["link_text"],
                corpus_candidate["found_on_url"], "A")

    if not (a_best and a_best[1] >= TIER_B_TRIGGER) and use_web:
        for q in queries:
            found_this_query = False
            for title, url in search_web(q):
                candidate_image, extract_method = extract_image(url, session=session)
                if not candidate_image:
                    continue
                result = score_match(
                    oem_name=d["oem_name"], model_name=d["model_name"],
                    model_number=d["model_number"], candidate_title=title,
                    candidate_url=url, device_category=device_category,
                )
                found_this_query = True
                if best is None or result["score"] > best[2]:
                    best = (candidate_image, extract_method, result["score"],
                            confidence_band(result["score"]), result["reasons"], title, url, "B")
            if found_this_query:
                break

    # Tier C: fires when Tier A and Tier B found literally nothing, OR when
    # they only found a low-confidence match -- the manufacturer's own
    # listing is trustworthy enough to be worth checking to upgrade a weak
    # guess, not just to fill a total gap. Never runs to upgrade a medium
    # or high-confidence hit (not worth the extra domain-lookup + search +
    # crawl cost when A/B already found something trustworthy), and never
    # replaces the existing hit with a worse-scoring Tier C candidate --
    # upgrading only ever helps, never hurts.
    existing_score = best[2] if best else None
    existing_band = best[3] if best else None
    oem_id = d["oem_id"]

    # Cache-with-live-fallback (Approach B, design doc's Final Gate
    # resolution): when the feature flag is on, check oem_catalog_cache
    # first -- cheap, no network -- before ever touching the throttled
    # live search/crawl below. NOT a hard cutover: an empty/no-good-hit
    # cache result falls straight through to the unchanged live path,
    # since the cache may simply not be populated yet for this OEM.
    # Deliberately NOT gated by use_web -- this is a local DB lookup, not
    # a live web call, so a --no-web run ("Tier A only, no Tier B/C") gets
    # to keep this fast, free hit rather than losing it too. Only the
    # actually-live parts below (domain resolution, site search/crawl)
    # stay gated by use_web.
    if images_config.USE_OEM_CATALOG_CACHE and (best is None or existing_band == "low"):
        cache_candidate = match_device_against_cache(
            conn, oem_id, d["oem_name"], d["model_name"], d["model_number"], device_category,
        )
        if cache_candidate and (best is None or cache_candidate["score"] > existing_score):
            best = (cache_candidate["image_url"], cache_candidate["method"], cache_candidate["score"],
                     cache_candidate["band"], cache_candidate["reasons"], cache_candidate["link_text"],
                     cache_candidate["found_on_url"], "C")
            existing_score = cache_candidate["score"]
            existing_band = cache_candidate["band"]

    if use_web and (best is None or existing_band == "low"):
        if oem_id not in oem_domain_cache:
            domain = domain_hint(d.get("website"), d.get("contact_company_email"))
            if domain and not domain_matches_oem(d["oem_name"], domain):
                domain = None
            if not domain:
                domain = find_domain_via_search(d["oem_name"])
            oem_domain_cache[oem_id] = domain
        domain = oem_domain_cache[oem_id]

        if domain:
            candidate = search_site_for_photo(domain, d["oem_name"], d["model_name"],
                                               d["model_number"], device_category, session=session)
            if not candidate:
                candidate = crawl_catalog_for_photo(domain, d["oem_name"], d["model_name"],
                                                     d["model_number"], device_category, session=session)
            if candidate and (best is None or candidate["score"] > existing_score):
                best = (candidate["image_url"], candidate["method"], candidate["score"],
                        candidate["band"], candidate["reasons"], candidate["link_text"],
                        candidate["found_on_url"], "C")

    if best:
        image_url, method, score, band, reasons, link_text, found_on_url, tier = best
    else:
        image_url, method, score, band, reasons, link_text, found_on_url, tier = (
            None, None, None, None, [], None, None, "none")

    if not image_url or is_junk_image(image_url, link_text):
        stats["no_candidate"] += 1
        if not dry_run:
            db.upsert_device_asset(conn, d["device_id"], d["oem_id"], "Photo", None,
                                    None, None, None, None, None, "none",
                                    ["no photo found"] if not image_url else ["junk image discarded"])
            conn.commit()
        print(f"[{seq}] device={d['device_id']} "
              f"'{(d['model_name'] or '')[:26]:26s}' -> EMPTY (no photo found)")
        return False

    if score < MIN_ACCEPTABLE_SCORE:
        # Below this floor, treat "found a candidate" the same as "found
        # nothing" -- don't write it to staging as a real 'low'-confidence
        # Photo row. Reused directly from cost.price_pipeline's own floor
        # (same shared score_match distribution, same failure mode) --
        # images_documents never had this gate at all until a live
        # spot-check of duplicate-image false positives in
        # device_asset_staging (2026-07-23) found the same "matched purely
        # on a coincidental shared generic word" pattern cost's floor was
        # already built to catch.
        stats["no_candidate"] += 1
        if not dry_run:
            db.upsert_device_asset(conn, d["device_id"], d["oem_id"], "Photo", None,
                                    None, None, None, None, None, "none",
                                    [f"best candidate scored {score:.1f} < {MIN_ACCEPTABLE_SCORE} floor, rejected"])
            conn.commit()
        print(f"[{seq}] device={d['device_id']} "
              f"'{(d['model_name'] or '')[:26]:26s}' -> EMPTY (best candidate scored {score:.1f}, below floor)")
        return False

    ok, content_type, content_length = validate_image_url(image_url, session=session)
    if not ok:
        stats["no_candidate"] += 1
        if not dry_run:
            db.upsert_device_asset(conn, d["device_id"], d["oem_id"], "Photo", image_url,
                                    link_text, found_on_url, content_type, content_length,
                                    None, "none", [f"failed HEAD validation (tier={tier})"])
            conn.commit()
        print(f"[{seq}] device={d['device_id']} "
              f"'{(d['model_name'] or '')[:26]:26s}' -> REJECTED (failed image validation)")
        return False

    asset_type, classification_method, class_reasons = classify_asset(link_text, image_url)
    stats[band] += 1
    if tier in tier_hits:
        tier_hits[tier] += 1
    if not dry_run:
        db.upsert_device_asset(conn, d["device_id"], d["oem_id"], asset_type, image_url,
                                link_text, found_on_url, content_type, content_length,
                                classification_method, band, reasons + class_reasons)
        conn.commit()
    print(f"[{seq}] device={d['device_id']} "
          f"'{(d['model_name'] or '')[:26]:26s}' -> {asset_type} score={score:>5} "
          f"({band:<6}) tier={tier:<3} [{image_url[:50]}]")
    return True


def run(limit, oem_id, dry_run, order="random", use_web=True, asset_types=None,
        reprocess_none=False):
    conn = get_connection()
    session = requests.Session()
    stats = {"high": 0, "medium": 0, "low": 0, "no_candidate": 0}
    tier_hits = {"A": 0, "B": 0, "C": 0}
    oem_domain_cache = {}
    found = 0
    t0 = time.time()

    devices = db.fetch_devices_needing_asset(conn, limit, oem_id, order, asset_types,
                                              reprocess_none=reprocess_none)
    print(f"Fetched {len(devices)} devices (limit={limit}, oem={oem_id or 'ALL'}, "
          f"dry_run={dry_run}, web={use_web})\n")
    for i, d in enumerate(devices, 1):
        if process_device(conn, d, use_web, dry_run, stats, tier_hits, session,
                           f"{i:>3}/{len(devices)}", oem_domain_cache):
            found += 1

    elapsed = time.time() - t0
    conn.close()

    hit = stats["high"] + stats["medium"] + stats["low"]
    processed = len(devices)
    print("\n" + "=" * 64)
    print(f"BATCH COMPLETE: {processed} devices tried in {elapsed:.1f}s"
          + (f" ({elapsed/processed:.2f}s/device)" if processed else ""))
    print(f"  ASSETS FOUND:    {hit}")
    print(f"    high (>=80):   {stats['high']}")
    print(f"    medium (55-79):{stats['medium']}")
    print(f"    low (<55):     {stats['low']}")
    print(f"  empty/rejected:  {stats['no_candidate']}")
    if processed:
        print(f"  hit rate:        {hit}/{processed} ({100*hit/processed:.1f}%)")
    print(f"  tier for chosen asset: A={tier_hits['A']}  B={tier_hits['B']}  C={tier_hits['C']}")
    print("=" * 64)
