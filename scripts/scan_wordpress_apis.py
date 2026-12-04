"""Find manufacturer websites that expose WordPress's public media search API.

Reads every distinct domain in ``data/oem_websites.csv`` and asks
``/wp-json/wp/v2/media?media_type=application&per_page=1`` (bare host, then
``www.``). A site counts only when it answers 200 with a JSON list and a
non-zero ``X-WP-Total`` header, i.e. it really lists documents.

Run from the repository root (resumable, safe to stop and rerun)::

    .venv/bin/python scripts/scan_wordpress_apis.py            # scan unchecked domains
    .venv/bin/python scripts/scan_wordpress_apis.py --rescan   # check everything again

Side effects: one or two small GETs per website; writes
``data/wordpress_apis.csv`` (domain, media_url, documents), which Doc Search
uses through ``docsearch/wordpress_source.py``, and the progress log
``data/.wordpress_scan_checked.txt`` (not committed).
"""
import argparse
import csv
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
SITES = ROOT / "data" / "oem_websites.csv"
OUT = ROOT / "data" / "wordpress_apis.csv"
CHECKED = ROOT / "data" / ".wordpress_scan_checked.txt"
HEADERS = {"User-Agent": "DocSearch/1.0 (document links)", "Accept": "application/json"}


def probe(domain):
    """Return ``(media_url, document_count)`` for a WordPress site, else None.

    Args:
        domain: bare host name such as ``example.com``.
    Side effects: up to two HTTP GETs.
    """
    for host in (domain, f"www.{domain}"):
        url = f"https://{host}/wp-json/wp/v2/media"
        try:
            with requests.get(url, params={"media_type": "application", "per_page": 1},
                              headers=HEADERS, timeout=(4, 7), stream=True) as response:
                if response.status_code != 200 or "json" not in response.headers.get("Content-Type", ""):
                    continue
                total = int(response.headers.get("X-WP-Total") or 0)
                # The final host may differ after a redirect; keep where it really lives.
                if total > 0 and response.raw.read(1, decode_content=True) == b"[":
                    return response.url.split("?")[0], total
        except (requests.RequestException, ValueError, OSError):
            continue
        except Exception:  # urllib3 decode errors and similar: treat as "not WordPress"
            continue
    return None


def main():
    """Scan all unchecked domains concurrently and append hits as they arrive."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=64)
    parser.add_argument("--rescan", action="store_true")
    args = parser.parse_args()
    if args.rescan:
        CHECKED.unlink(missing_ok=True)
        OUT.unlink(missing_ok=True)
    with SITES.open(encoding="utf-8-sig", newline="") as stream:
        domains = {r["domain"].strip().lower().removeprefix("www.") for r in csv.DictReader(stream) if r["domain"]}
    domains = {d for d in domains if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", d)}
    done = set(CHECKED.read_text().split()) if CHECKED.exists() else set()
    todo = sorted(domains - done)
    print(f"{len(domains)} domains, {len(todo)} to check", flush=True)
    new_file, hits = not OUT.exists(), 0
    with OUT.open("a", newline="") as out, CHECKED.open("a") as log:
        writer = csv.writer(out)
        if new_file:
            writer.writerow(["domain", "media_url", "documents"])
        with ThreadPoolExecutor(args.workers) as pool:
            futures = {pool.submit(probe, d): d for d in todo}
            for n, future in enumerate(as_completed(futures), 1):
                domain, found = futures[future], future.result()
                if found:
                    hits += 1
                    writer.writerow([domain, *found])
                    out.flush()
                log.write(domain + "\n")
                if n % 500 == 0:
                    log.flush()
                    print(f"{n}/{len(todo)} checked, {hits} WordPress", flush=True)
    print(f"done: {hits} new WordPress sites", flush=True)


if __name__ == "__main__":
    main()
    os._exit(0)
