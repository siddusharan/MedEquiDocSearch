#!/usr/bin/env python3
"""
Find candidate official websites for OEM companies that have no domain/website
on file, using Scrapling to scrape Bing search results.

Each company gets a hard wall-clock budget (--timeout-sec). If a lookup runs
longer than that (stuck navigation, dead connection, etc.) it's flagged
"timeout" and the run moves on immediately instead of stalling — no company
can block the batch for more than the budget.

Usage:
    python3 find_websites.py --limit 30 --out results.csv
"""
import argparse
import base64
import csv
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone

import openpyxl

XLSX_PATH = "2026-09-02-oem-families.xlsx"
WORKER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "website_worker.py")

# Domains that are directories / aggregators / social / not-the-company-itself.
# Results on these domains are skipped when picking the "best" candidate.
BLOCKLIST_SUBSTR = [
    "bing.com", "google.com", "duckduckgo.com",
    "wikipedia.org", "linkedin.com", "facebook.com", "twitter.com", "x.com",
    "instagram.com", "youtube.com",
    "dnb.com", "zoominfo.com", "bloomberg.com", "crunchbase.com",
    "opencorporates.com", "glassdoor.com", "indeed.com",
    "yellowpages.com", "yelp.com", "mapquest.com",
    "medicregister.com", "chemdmart.com", "cmocro.com", "patsnap.com",
    "discovery.patsnap.com", "buzzfile.com", "manta.com", "dandb.com",
    "rocketreach.co", "apollo.io", "owler.com", "pitchbook.com",
    "sec.gov", "fda.gov", "accessdata.fda.gov",
    "amazon.com", "ebay.com", "alibaba.com", "made-in-china.com",
    "globalspec.com", "thomasnet.com", "kompass.com", "europages.com",
    "wlw.de", "cylex", "opengovus.com", "bizapedia.com",
    "visualvisitor.com", "allbiz.com", "processregister.com",
    "resonantclinical.com",  # patient-portal subdomain, not company site
    # Generic reference / social / news / forum sites. A long-lived scraping
    # session can start getting served irrelevant "decoy" results (observed:
    # Bing returning things like reddit.com, britannica.com, nbcnews.com,
    # microsoft.com for completely unrelated company-name queries after
    # sustained volume from one session). None of these are ever a small/mid
    # OEM manufacturer's own site, so block them outright rather than trust
    # a name-token match against them.
    "reddit.com", "discord.com", "quora.com", "pinterest.com", "tumblr.com",
    "stackexchange.com", "stackoverflow.com", "medium.com",
    "britannica.com", "merriam-webster.com", "dictionary.com", "wikihow.com",
    "wordreference.com", "wiktionary.org",
    "mlb.com", "espn.com", "nba.com", "nfl.com",
    "cnn.com", "bbc.com", "bbc.co.uk", "nytimes.com", "forbes.com",
    "nbcnews.com", "washingtonpost.com", "usatoday.com", "parade.com",
    "microsoft.com", "gemini.google", "about.google",
    "webmd.com", ".gov", "superpages.com",
    "obsproject.com", "wise.com", "boxed.com",
    "dior.com", "christies.com", "discounttire.com", "erablue.id",
    "summerplaceal.com", "ohiogamefishing.com", "crocodile.co.jp",
    "shoppersvalue.com", "maprealsize.com", "leadiq.com",
    # Stock-quote / financial-data pages: real but never a company's own site.
    "finance.yahoo.com", "marketwatch.com", "stockanalysis.com",
    "wsj.com/market-data", "google.com/finance", "morningstar.com",
]


# Names that don't identify a real company — FDA filings use these as
# placeholders when the manufacturer is redacted / not supplied. Looking any
# of these up just token-matches junk ("Unknown Manufacturer" -> unknownworlds.com,
# the Subnautica game studio, flagged "high" because "unknown" is in the domain).
# Never search these; emit confidence "none" directly.
# Words that mean "no real name here". If one of these appears as a *whole
# word* the name doesn't identify a company — don't search it.
PLACEHOLDER_WORD_RE = re.compile(
    r"\b("
    r"unknown|unspecified|unidentified|undisclosed|redacted|confidential|"
    r"withheld|tbd|"
    r"not[\s-]*(available|provided|applicable|specified|listed|known)|"
    r"no[\s-]*name|to[\s-]*be[\s-]*determined"
    r")\b",
    re.I,
)
# Bare "N/A" / "NA" / "None" / all-punctuation, as the entire name.
PLACEHOLDER_EXACT_RE = re.compile(r"^\W*(n\.?/?a|none|null|nil|\W+)\W*$", re.I)


def is_placeholder_name(name):
    if not name or not name.strip():
        return True
    n = name.strip()
    return bool(PLACEHOLDER_EXACT_RE.match(n) or PLACEHOLDER_WORD_RE.search(n))


def load_no_website_oems(limit, offset=0):
    wb = openpyxl.load_workbook(XLSX_PATH, read_only=True)
    ws = wb["oems"]
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    idx = {name: i for i, name in enumerate(header)}
    out = []
    seen_names = set()
    skipped = 0
    for r in rows[1:]:
        domain = r[idx["domain"]]
        website_on_file = r[idx["website_on_file"]]
        suggested = r[idx["suggested_website"]]
        name = r[idx["oem_name"]]
        if domain or website_on_file or suggested:
            continue
        if not name:
            continue
        if is_placeholder_name(name):
            continue
        key = name.strip().lower()
        if key in seen_names:
            continue
        seen_names.add(key)
        if skipped < offset:
            skipped += 1
            continue
        out.append({
            "oem_id": r[idx["oem_id"]],
            "oem_name": name,
            "family_id": r[idx["family_id"]],
        })
        if len(out) >= limit:
            break
    return out


def decode_bing_redirect(href):
    """Bing wraps result links as https://www.bing.com/ck/a?...&u=a1<base64url>&...
    Decode the u= param to get the real URL. Falls back to href if it's already
    a plain URL."""
    if "bing.com/ck/a" not in href:
        return href
    qs = urllib.parse.urlparse(href).query
    params = urllib.parse.parse_qs(qs)
    u = params.get("u", [None])[0]
    if not u:
        return href
    # Bing prefixes the base64 payload with "a1"
    if u.startswith("a1"):
        u = u[2:]
    # pad base64
    padded = u + "=" * (-len(u) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8", errors="ignore")
        return decoded
    except Exception:
        return href


def decode_ddg_lite_redirect(href):
    """lite.duckduckgo.com/lite/ wraps result links as
    //duckduckgo.com/l/?uddg=<url-encoded real URL>&rut=... . Decode the
    uddg= param to get the real URL -- much simpler than Bing's base64
    wrapper or Google's opaque /goto?url=CAES... token, since it's a plain
    urlencoded value. Falls back to href if it's already a plain URL or the
    param is missing."""
    if "uddg=" not in href:
        return href
    qs = urllib.parse.urlparse(href).query
    target = urllib.parse.parse_qs(qs).get("uddg", [None])[0]
    return target or href


def domain_of(url):
    try:
        netloc = urllib.parse.urlparse(url).netloc.lower()
        # NOTE: this used to be netloc.lstrip("www."), which is a bug —
        # str.lstrip() strips a *set of characters*, not a prefix string,
        # so "www.webmd.com" loses the leading "w" of "webmd" too, becoming
        # "ebmd.com". That silently broke every blocklist/name-match check
        # against any domain starting with "w" (wikipedia.org, webmd.com,
        # wikihow.com, wordreference.com, ...) for the entire time this
        # function existed. Use an actual prefix strip instead.
        if netloc.startswith("www."):
            netloc = netloc[4:]
        return netloc
    except Exception:
        return ""


def is_blocked(url):
    """Check the candidate's domain against BLOCKLIST_SUBSTR.

    Real bug caught live 2026-09-24 (ddg_lite rescout batch, ARTHREX, INC.):
    this used to be a blind `b in d` substring test against the whole
    domain, so a short blocklist entry like "x.com" (meant to catch
    Twitter/X) matched as a substring of "arthrex.com" too -- and would
    equally false-positive on any other domain ending in a letter + "x.com"
    (netflix.com, fedex.com, xerox.com, ...). Path-qualified blocklist
    entries (e.g. "wsj.com/market-data") legitimately need substring
    matching since they're not a bare domain, so entries without a "/" are
    now matched as an actual domain suffix (d == b or d.endswith("." + b))
    instead.
    """
    d = domain_of(url)
    for b in BLOCKLIST_SUBSTR:
        if "/" in b:
            # Path-qualified entry (e.g. "wsj.com/market-data") -- domain_of()
            # only ever returns a bare netloc, so this branch can't actually
            # match anything today; kept as substring rather than silently
            # dropping the entry, in case domain_of() ever starts carrying path.
            if b in d:
                return True
        elif b.startswith("."):
            # Bare TLD/suffix entry (e.g. ".gov") -- match as a domain suffix
            # directly, not "." + b which would double the leading dot.
            if d.endswith(b):
                return True
        elif d == b or d.endswith("." + b):
            return True
    return False


def search_company(session, name, max_results=8):
    query = f"{name} official website"
    url = "https://www.bing.com/search?q=" + urllib.parse.quote(query)
    r = session.fetch(url, network_idle=True)
    results = r.css("li.b_algo h2 a")
    candidates = []
    for a in results[:max_results]:
        href = a.attrib.get("href", "")
        title = a.get_all_text()
        real_url = decode_bing_redirect(href)
        candidates.append((real_url, title))
    return candidates


def search_company_google(session, name, max_results=8):
    """Google variant of search_company, used by rescout_durable_oems.py.

    Live-tested 2026-09-24 against Bing and DuckDuckGo for this batch and
    both were unusable: Bing serves decoy/generic SERPs for smaller,
    less-searched company names (e.g. "American Diagnostic Corp official
    website" returned nothing but American Airlines results across all 10
    hits, even quoted as an exact phrase -- big/well-known names like
    "Zimmer Biomet" still resolved fine, so it's specific to low-volume
    queries, not a global outage), and DuckDuckGo's /html/ endpoint served
    a hard anomaly.js bot-check interstitial (HTTP 202, zero results) to
    this stealth session outright. Google returned correct results for
    every spot-checked company (including the exact adctoday.com the user
    flagged the DB's stale website value against).

    Google's result links are wrapped in an opaque `/goto?url=CAES...`
    redirect token now (not the simple base64 Bing uses), which can't be
    decoded locally -- it requires a real server round trip to resolve.
    Instead of following it, this reads the plain-text <cite> element
    Google renders under each result (e.g. "https://www.adctoday.com"),
    which is cheaper and avoids an extra network hop per candidate.
    Results render in div.tF2Cxc containers pairing one <h3> (title) with
    one <cite> (display URL) each -- confirmed against live Google HTML
    2026-09-24; Google can and does change this markup without notice, so
    this selector is the first thing to re-check if this function starts
    returning nothing.
    """
    query = f"{name} official website"
    url = "https://www.google.com/search?q=" + urllib.parse.quote(query)
    r = session.fetch(url, network_idle=True)
    blocks = r.css("div.tF2Cxc")
    candidates = []
    for b in blocks[:max_results]:
        h3 = b.css("h3")
        cite = b.css("cite")
        if not h3 or not cite:
            continue
        title = h3[0].get_all_text()
        # <cite> text is the display URL, sometimes followed by a
        # "\n › breadcrumb › path" suffix for deep links -- only the first
        # line is the domain/URL itself.
        cite_text = cite[0].get_all_text().split("\n")[0].strip()
        if not cite_text:
            continue
        real_url = cite_text if "://" in cite_text else "https://" + cite_text
        candidates.append((real_url, title))
    return candidates


def search_company_ddg_lite(session, name, max_results=8):
    """lite.duckduckgo.com variant of search_company, used by
    rescout_durable_oems.py's default engine.

    Live-tested 2026-09-24 as a third option after Bing and Google both
    turned out unusable for this batch: Bing serves decoy/generic SERPs for
    smaller company names (see search_company_google's docstring), and
    Google returned correct results at first but its rate limiter tripped
    (HTTP 429 + CAPTCHA) after ~40-50 light queries in 15 minutes, with no
    proxy pool available in this repo to route around it.

    duckduckgo.com/html/ (the endpoint search_company_google's sibling
    would have used for DuckDuckGo) hard-blocks this stealth session with
    an anomaly.js challenge -- but lite.duckduckgo.com/lite/, DDG's
    low-JS/text-browser-oriented endpoint, does not: spot-checked against
    ~20 companies (including the two that broke Bing -- American Diagnostic
    Corp -> adctoday.com, GF Health Products -> grahamfield.com -- and
    several small/obscure OEMs) with correct results and zero blocks. This
    is a different, lighter server endpoint DDG itself serves to low-JS
    clients, not a bypass of DDG's own anti-bot system -- the /html/
    endpoint's block is left as-is.

    Result links are wrapped in DuckDuckGo's own redirect
    (//duckduckgo.com/l/?uddg=<urlencoded target>&rut=...), decoded via
    decode_ddg_lite_redirect rather than followed, same reasoning as
    Bing's decode_bing_redirect.
    """
    query = f"{name} official website"
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
    r = session.fetch(url, network_idle=True)
    results = r.css("a.result-link")
    candidates = []
    for a in results[:max_results]:
        href = a.attrib.get("href", "")
        title = a.get_all_text()
        real_url = decode_ddg_lite_redirect(href)
        candidates.append((real_url, title))
    return candidates


def normalize(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def name_tokens(name):
    # strip common corporate suffixes before comparing to a domain
    stop = {"inc", "llc", "ltd", "limited", "corp", "corporation", "co",
            "company", "gmbh", "ab", "sa", "srl", "bv", "nv", "plc",
            "group", "technologies", "technology", "medical", "systems"}
    words = re.findall(r"[a-z0-9]+", name.lower())
    return [w for w in words if w not in stop and len(w) > 2]


def name_matches_domain(name, url):
    """Loose check: does any significant word from the company name appear
    in the candidate domain? Used only as a confidence flag, not a filter."""
    dom = normalize(domain_of(url))
    for tok in name_tokens(name):
        if tok in dom:
            return True
    return False


def pick_best(candidates, name):
    for url, title in candidates:
        if url and not is_blocked(url):
            confidence = "high" if name_matches_domain(name, url) else "low"
            return url, title, confidence
    return (None, None, "none")


FIELDNAMES = [
    "oem_id", "oem_name", "family_id",
    "candidate_website", "confidence", "candidate_title", "top_domains_seen",
    "started_at", "finished_at", "duration_sec",
]


def process_one(session, t, engine="bing"):
    """Look up one OEM's candidate website via the given search engine.

    engine: "bing" (default, find_websites.py's original behavior),
    "google" (website_worker_google.py), or "ddg_lite" (website_worker_
    ddg_lite.py / rescout_durable_oems.py's default -- see
    search_company_ddg_lite's docstring for why Bing/Google/DDG's own
    /html/ endpoint were all dropped in favor of this one for the
    durable-OEM rescout).
    """
    name = t["oem_name"]
    # Defensive: retry passes feed names straight in without going through
    # load_no_website_oems(), so re-check the placeholder guard here too.
    if is_placeholder_name(name):
        return {
            "oem_id": t["oem_id"],
            "oem_name": name,
            "family_id": t["family_id"],
            "candidate_website": "",
            "confidence": "none",
            "candidate_title": "SKIPPED: placeholder / non-identifying name",
            "top_domains_seen": "",
        }
    search_fns = {"google": search_company_google, "ddg_lite": search_company_ddg_lite}
    search_fn = search_fns.get(engine, search_company)
    candidates = search_fn(session, name)
    best_url, best_title, confidence = pick_best(candidates, name)
    all_domains = [domain_of(u) for u, _ in candidates if u]
    return {
        "oem_id": t["oem_id"],
        "oem_name": name,
        "family_id": t["family_id"],
        "candidate_website": best_url or "",
        "confidence": confidence,
        "candidate_title": best_title or "",
        "top_domains_seen": " | ".join(all_domains[:5]),
    }


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Worker:
    """Supervises a long-lived website_worker.py subprocess and enforces a
    hard wall-clock timeout per request.

    This is deliberately OS-process based rather than in-process
    signal/thread cancellation: Playwright's sync API runs its own event
    loop internally, and a stuck call there does not reliably respond to
    SIGALRM or a cooperative cancellation flag. A subprocess can always be
    SIGKILL-ed regardless of what it's doing, which is the only timeout
    that's actually guaranteed to un-stick the batch.
    """

    def __init__(self, worker_path=WORKER_PATH):
        self.worker_path = worker_path
        self.proc = None
        self._out_q = None
        self._reader_thread = None
        self._spawn()

    def _spawn(self):
        self.proc = subprocess.Popen(
            [sys.executable, self.worker_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self._out_q = queue.Queue()

        def _reader():
            try:
                for line in self.proc.stdout:
                    self._out_q.put(line)
            except Exception:
                pass

        self._reader_thread = threading.Thread(target=_reader, daemon=True)
        self._reader_thread.start()

    def kill(self):
        try:
            self.proc.kill()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass

    def restart(self):
        self.kill()
        self._spawn()

    def request(self, t, timeout_sec):
        """Send one lookup request and wait up to timeout_sec for a reply.
        Returns (result_dict_or_None, timed_out_bool, error_msg_or_None).
        On timeout, a broken pipe, or an exception reported by the worker
        itself, the subprocess is killed and replaced so the next call
        starts from a known-good browser state. Restarting on a plain
        in-worker exception (not just a timeout) matters: a stuck/corrupted
        page context inside that Chrome instance otherwise keeps failing
        the same way on every subsequent request with no way to recover."""
        payload = json.dumps({
            "oem_id": t["oem_id"], "oem_name": t["oem_name"],
            "family_id": t["family_id"],
        })
        try:
            self.proc.stdin.write(payload + "\n")
            self.proc.stdin.flush()
        except Exception as e:
            self.restart()
            return None, True, f"write failed: {e}"

        try:
            line = self._out_q.get(timeout=timeout_sec)
        except queue.Empty:
            self.restart()
            return None, True, "no reply within timeout"

        try:
            result = json.loads(line)
        except Exception as e:
            self.restart()
            return None, True, f"bad reply: {e}"

        if "error" in result:
            self.restart()
            return None, False, result["error"]
        return result, False, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--out", default="website_results.csv")
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--timeout-sec", type=int, default=25,
                     help="Hard per-company wall-clock budget, enforced by "
                          "SIGKILL-ing the worker subprocess if it doesn't "
                          "answer in time. Guarantees no single company can "
                          "stall the batch for longer than this.")
    ap.add_argument("--restart-every", type=int, default=150,
                     help="Restart the worker subprocess every N requests "
                          "even absent a timeout, to avoid memory/staleness "
                          "buildup on long runs.")
    args = ap.parse_args()

    targets = load_no_website_oems(args.limit, offset=args.offset)
    print(f"Loaded {len(targets)} companies with no website on file "
          f"(offset={args.offset}). Per-item timeout: {args.timeout_sec}s.")

    f = open(args.out, "w", newline="", encoding="utf-8")
    writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
    writer.writeheader()

    worker = Worker()
    since_restart = 0
    try:
        for i, t in enumerate(targets, 1):
            name = t["oem_name"]
            print(f"[{i}/{len(targets)}] {name} ...", end=" ", flush=True)

            started = now_iso()
            t0 = time.monotonic()
            result, timed_out, error_msg = worker.request(t, args.timeout_sec)
            finished = now_iso()
            duration = round(time.monotonic() - t0, 2)
            worker_was_restarted = timed_out or (error_msg is not None)

            if result is not None:
                row = {
                    "oem_id": t["oem_id"],
                    "oem_name": name,
                    "family_id": t["family_id"],
                    "candidate_website": result.get("candidate_website") or "",
                    "confidence": result.get("confidence") or "none",
                    "candidate_title": result.get("candidate_title") or "",
                    "top_domains_seen": result.get("top_domains_seen") or "",
                }
            else:
                row = {
                    "oem_id": t["oem_id"],
                    "oem_name": name,
                    "family_id": t["family_id"],
                    "candidate_website": "",
                    "confidence": "timeout" if timed_out else "error",
                    "candidate_title": f"ERROR: {error_msg}" if error_msg else "",
                    "top_domains_seen": "",
                }
            row["started_at"] = started
            row["finished_at"] = finished
            row["duration_sec"] = duration

            print(f"-> {row['candidate_website'] or 'NOT FOUND'} "
                  f"[{row['confidence']}] ({duration}s)")
            writer.writerow(row)
            f.flush()

            since_restart += 1
            # worker.request() already force-restarted the subprocess on a
            # timeout or a reported error. Only handle the routine scheduled
            # restart here.
            if not worker_was_restarted and since_restart >= args.restart_every:
                print("--- restarting worker subprocess (scheduled) ---")
                worker.restart()
                since_restart = 0
            elif worker_was_restarted:
                since_restart = 0

            time.sleep(args.delay)
    finally:
        worker.kill()
        f.close()

    print(f"\nWrote results to {args.out}")


if __name__ == "__main__":
    main()
