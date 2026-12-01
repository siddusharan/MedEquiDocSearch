"""
Generic Tier 2 (HTML-crawl) Stage 1 engine for OemCrawlProfile-driven
vendor document pipelines -- the shape a vendor with no JSON search API
needs (e.g. Grason-Stadler). Structurally different from Tier 1's engine
(oem_api_search.py) in one key way: there's no per-query search to call,
so the whole site is crawled **once** up front
(`profile.discover_candidates`), and every device is then matched
locally against that one candidate list, instead of searching per-term
per-device.

Read-only against the vendor's site; no DB writes here. Writes confirmed
matches to `profile.out_path` (or an override) for
oem_api_pipeline.run_pipeline to consume -- Stage 2 is fully shared with
Tier 1, unmodified.
"""
import json
import signal
import sys
import time

import requests

from common import config as common_config
from common.db import get_connection
from images_documents.oem_api_search import normalize


def write_output(confirmed, out_path, partial=False):
    with open(out_path, "w") as f:
        json.dump(confirmed, f, indent=2)
    if partial:
        print(f"[checkpoint] wrote {len(confirmed)} matches so far to {out_path}", flush=True)


def run_search(profile, oem_ids=None, limit=None, out_path=None):
    """
    Core sweep for one vendor crawl profile. `oem_ids`/`limit` let a
    smaller validation run be driven directly, mirroring
    oem_api_search.run_search.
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

    print("crawling site (once)...", flush=True)
    candidates = list(profile.discover_candidates(session))
    print(f"discovered {len(candidates)} candidate document(s)", flush=True)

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

    for device_id, model_number, model_name, oem_id, oem_name in devices:
        tested += 1
        device = {"device_id": device_id, "model_number": model_number,
                   "model_name": model_name, "oem_id": oem_id, "oem_name": oem_name}

        seen_doc_ids = set()
        seen_titles = set()
        device_matches = []
        for candidate in candidates:
            doc_id = profile.doc_id(candidate)
            if doc_id in seen_doc_ids:
                continue
            hit = profile.match_candidate(device, candidate)
            if hit:
                norm_title = normalize(profile.doc_title(candidate))
                if norm_title in seen_titles:
                    seen_doc_ids.add(doc_id)
                    continue
                seen_doc_ids.add(doc_id)
                seen_titles.add(norm_title)
                match = {
                    "device_id": device_id, "oem_id": oem_id, "oem_name": oem_name,
                    "model_number": model_number, "model_name": model_name,
                    "document_id": doc_id, "title": profile.doc_title(candidate),
                }
                match.update(hit)  # search_term, match_field, matched_value
                match.update(profile.extra_fields(candidate))
                device_matches.append(match)
                if len(device_matches) >= profile.max_matches_per_device:
                    break

        confirmed.extend(device_matches)
        print(f"[{tested}/{len(devices)}] device={device_id} oem={oem_name!r} "
              f"-> {len(device_matches)} match(es)", flush=True)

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
