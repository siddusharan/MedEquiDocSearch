"""
Generic Stage 1 (verify matches) engine for OemApiProfile-driven vendor
document pipelines. Replaces the duplicated bodies of
scripts/baxter_verify_matches.py and scripts/siemens_verify_matches.py --
the DB query, per-device term/dedup/cap loop, SIGTERM/SIGINT checkpoint
handling, and periodic-flush cadence are identical across both today and
live here once; only how to search a given vendor's API and how to decide
a result matches (`profile.search_term` / `profile.match_result`) differ,
and those stay in each profile module.

Read-only against the vendor's API; no DB writes here. Writes confirmed
matches to `profile.out_path` (or an override) for
oem_api_pipeline.run_pipeline to consume.
"""
import json
import re
import signal
import sys
import time

import requests

from common import config as common_config
from common.db import get_connection


def normalize(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def looks_like_identifier(s):
    if not s:
        return False
    su = s.strip().upper()
    if su in ("NA", "N/A", "NOT APPLICABLE", ""):
        return False
    norm = normalize(s)
    return len(norm) >= 4 and any(ch.isdigit() for ch in norm)


def candidate_terms(model_number, model_name):
    terms = []
    for val in (model_number, model_name):
        if looks_like_identifier(val) and val not in terms:
            terms.append(val)
    return terms


def write_output(confirmed, out_path, partial=False):
    with open(out_path, "w") as f:
        json.dump(confirmed, f, indent=2)
    if partial:
        print(f"[checkpoint] wrote {len(confirmed)} matches so far to {out_path}", flush=True)


def run_search(profile, oem_ids=None, limit=None, out_path=None):
    """
    Core sweep for one vendor profile. `oem_ids`/`limit` let a smaller
    validation run be driven directly (e.g. one OEM only) without going
    through argv -- mirrors baxter_verify_matches.py's `run()`.
    """
    out = out_path or profile.out_path

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        select d.device_id, d.model_number, d.model_name, o.oem_id, o.oem_name
        from catalog.device_details d
        join catalog.oem_details o on o.oem_id = d.oem_id
        where d.oem_id = ANY(%s)
        """,
        (oem_ids or profile.oem_ids,),
    )
    devices = cur.fetchall()
    conn.close()
    if limit:
        devices = devices[:limit]

    session = requests.Session()
    session.headers.update(common_config.SHARED_HTTP_HEADERS)
    confirmed = []
    tested = 0
    t0 = time.time()

    def handle_stop(signum, frame):
        print(f"\n[interrupted] tested {tested}/{len(devices)} so far, flushing {len(confirmed)} "
              f"confirmed matches before exit", flush=True)
        write_output(confirmed, out)
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    milestone_written = False
    get_terms = profile.candidate_terms or candidate_terms

    for device_id, model_number, model_name, oem_id, oem_name in devices:
        terms = get_terms(model_number, model_name)
        if not terms:
            continue
        tested += 1

        seen_doc_ids = set()
        seen_titles = set()
        device_matches = []
        for term in terms:
            norm_term = normalize(term)
            for r in profile.search_term(session, term):
                doc_id = profile.doc_id(r)
                if doc_id in seen_doc_ids:
                    continue
                hit = profile.match_result(norm_term, r, term=term)
                if hit:
                    # Usually (field, value) -- a plain, verified-by-substring
                    # match, "high" confidence by default. A profile that
                    # needs a lower-confidence fallback (e.g. Philips'
                    # family-token match, where the exact software version
                    # isn't verifiable from catalog data alone) can instead
                    # return a 3-tuple (field, value, confidence).
                    if len(hit) == 3:
                        match_field, matched_value, confidence = hit
                    else:
                        match_field, matched_value = hit
                        confidence = "high"
                    norm_title = normalize(profile.doc_title(r))
                    if norm_title in seen_titles:
                        seen_doc_ids.add(doc_id)
                        continue
                    seen_doc_ids.add(doc_id)
                    seen_titles.add(norm_title)
                    match = {
                        "device_id": device_id, "oem_id": oem_id, "oem_name": oem_name,
                        "model_number": model_number, "model_name": model_name,
                        "search_term": term, "document_id": doc_id,
                        "title": profile.doc_title(r),
                        "match_field": match_field, "matched_value": matched_value,
                        "confidence": confidence,
                    }
                    match.update(profile.extra_fields(r))
                    device_matches.append(match)
                    if len(device_matches) >= profile.max_matches_per_device:
                        break
                time.sleep(0.02)
            if len(device_matches) >= profile.max_matches_per_device:
                break
            time.sleep(0.1)

        confirmed.extend(device_matches)
        print(f"[{tested}/{len(devices)}] device={device_id} oem={oem_name!r} "
              f"terms={terms} -> {len(device_matches)} match(es)", flush=True)

        if not milestone_written and len(confirmed) >= 50:
            write_output(confirmed, out, partial=True)
            milestone_written = True
        if tested % profile.checkpoint_every == 0:
            elapsed = time.time() - t0
            print(f"tested {tested}/{len(devices)}, confirmed {len(confirmed)}, {elapsed:.0f}s elapsed", flush=True)
            write_output(confirmed, out, partial=True)

    write_output(confirmed, out)
    elapsed = time.time() - t0
    print(f"\nDONE: tested {tested} devices, confirmed {len(confirmed)} real matches in {elapsed:.0f}s")
    print(f"written to {out}")
    return confirmed
