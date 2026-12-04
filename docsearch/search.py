"""Live search worker: find documents for one manufacturer + model.

Run directly (``python docsearch/search.py "<manufacturer>" "<model>"``) it
prints ``{"documents": [...], "report": [...]}`` as JSON on stdout; the web
server (``server.py``) runs it this way in a subprocess for every search. See
``docs/how-it-works.md`` for the stage diagram.
"""
import json
import re
import sys
from time import monotonic
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

from matching import exact_phrase, rank_manual


GE_PLANNING = "https://www.gehealthcare.com/en-us/support/site-planning"


class DocumentLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.row_links = None
        self.first_cell = None
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row_links, self.first_cell = [], None
        elif tag in {"td", "th"} and self.row_links is not None and self.first_cell is None:
            self.first_cell = []
        elif tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.anchor = (href, [])
                if self.row_links is not None:
                    self.row_links.append(self.anchor)
                else:
                    self.links.append((href, self.anchor[1], ""))

    def handle_data(self, data):
        if isinstance(self.first_cell, list):
            self.first_cell.append(data)
        if self.anchor is not None:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and isinstance(self.first_cell, list):
            self.first_cell = " ".join(self.first_cell).strip()
        elif tag == "a":
            self.anchor = None
        elif tag == "tr" and self.row_links is not None:
            for href, title in self.row_links:
                self.links.append((href, title, self.first_cell or ""))
            self.row_links, self.first_cell = None, None


def ge_documents(model_match):
    request = Request(GE_PLANNING, headers={"User-Agent": "DocSearch/1.0 (document links)"})
    with urlopen(request, timeout=6) as response:
        parser = DocumentLinks()
        parser.feed(response.read(4_000_000).decode("utf-8", errors="replace"))
    results = {}
    for href, title, product in parser.links:
        url = urljoin(GE_PLANNING, href)
        parts = urlsplit(url)
        path = unquote(parts.path)
        if parts.scheme != "https" or parts.hostname != "www.gehealthcare.com":
            continue
        row_matches = isinstance(product, str) and model_match.search(product)
        if not row_matches and not model_match.search(path):
            continue
        suffix = path.lower().rsplit(".", 1)[-1]
        if row_matches and path.rstrip("/") in {"/support/manuals", "/en-us/support/manuals"} and parts.query:
            category = "Manufacturer Manual Lookup"
        elif "/site-planning/" in path.lower() and suffix in {"pdf", "dwg", "rvt"}:
            category = "Site Planning Document" if suffix == "pdf" else "Planning Drawing"
            if re.search(r"pre[-_ ]?installation", path, re.I):
                category = "Pre-Installation Manual"
        else:
            continue
        result = {
            "url": url, "category": category, "confidence": "manufacturer site",
            "manufacturer": "GE HealthCare",
        }
        if category == "Manufacturer Manual Lookup":
            result["title"] = "Open manual " + " ".join(" ".join(title).split())
        results.setdefault(url, result)
    return list(results.values())


MAKER_ALIASES = {
    "ge": "gehealthcare", "generalelectric": "gehealthcare",
    "siemenshealthineers": "siemens", "siemensmedical": "siemens",
    "siemensmedicalsolutions": "siemens",
    "philipshealthcare": "philips", "strykercorporation": "stryker",
    "hologicinc": "hologic", "freseniusmedicalcare": "fresenius",
}

# Public vendor indexes. Document URLs are discovered from their current HTML.
PHILIPS_MRI_HUB = "https://www.usa.philips.com/healthcare/technology/blueseal-helium-free-mri"
DOCUMENT_HUBS = {
    "philips": ("https://www.usa.philips.com/healthcare/image-guided-therapy",
                "https://www.usa.philips.com/healthcare/brand/azurion-image-guided-therapy-system"),
    "stryker": ("https://www.stryker.com/us/en/emergency-care/product-resources.html",),
    "hologic": ("https://www.hologic.com/package-inserts",),
    "fresenius": ("https://freseniusmedicalcare.com/en-us/support/product-support-documents/operators-manuals-hemodialysis-hd/",),
}


def hub_documents(maker, manufacturer, model, model_match, session):
    from bs4 import BeautifulSoup
    from requests import RequestException
    from images_documents.classification import classify_document
    from images_documents.discovery.oem_catalog_crawl import _response_too_large
    from images_documents.discovery.product_page_documents import extract_document_links

    results = {}
    hubs = DOCUMENT_HUBS.get(maker, ())
    family_match = None
    if maker == "philips":
        # A trailing modality can describe a family, without being in its document title.
        family, count = re.subn(r"\s+MRI?\s*$", "", model, flags=re.I)
        if count and len(re.findall(r"[A-Za-z]", family)) >= 5 and not re.search(r"\d", family):
            family_match = exact_phrase(family)
        hubs = ((PHILIPS_MRI_HUB,) + hubs if re.search(r"\bMRI?\b", model, re.I)
                else hubs + (PHILIPS_MRI_HUB,))

    for hub in hubs:
        params = {"search_api_fulltext": model} if maker == "hologic" else None
        try:
            response = session.get(hub, params=params)
        except RequestException as exc:
            print(f"{maker} document hub: {exc}", file=sys.stderr)
            continue
        if not response.ok or _response_too_large(response):
            continue
        host = urlsplit(hub).hostname
        if urlsplit(response.url).hostname != host:
            continue
        pages = [(response, False)]
        if maker == "hologic":
            soup = BeautifulSoup(response.text, "lxml")
            paths = set()
            for anchor in soup.select("a[href]"):
                child = urlsplit(urljoin(response.url, anchor["href"]))
                if (child.scheme == "https" and child.hostname == host
                        and child.path.startswith("/package-inserts/")
                        and model_match.search(unquote(child.path))):
                    paths.add(child.path)
            for path in sorted(paths)[:2]:
                page = session.get(urljoin(hub, path))
                if page.ok and urlsplit(page.url).hostname == host and not _response_too_large(page):
                    pages.append((page, True))
        for page, model_page in pages:
            links = extract_document_links(page.text, page.url)
            if model_page:
                soup = BeautifulSoup(page.text, "lxml")
                for card in soup.select(".content-insert"):
                    heading = card.select_one(".title-insert")
                    download = card.select_one('a[href^="/file/"][href*="/download"]')
                    if not heading or not download:
                        continue
                    title = heading.get_text(" ", strip=True)
                    if model_match.search(title):
                        links.append((urljoin(page.url, download["href"]), title))
            for url, title in links:
                path = unquote(urlsplit(url).path)
                label = f"{title or ''} {path}"
                is_family_document = (
                    hub == PHILIPS_MRI_HUB
                    and family_match is not None
                    and family_match.search(label)
                    and re.search(r"\bbrochure\b", label, re.I)
                )
                if not model_match.search(label) and not is_family_document:
                    continue
                if "@" not in model and re.search(rf"{model_match.pattern}\s*@\s*Home\b", label, re.I):
                    continue
                category = classify_document(url=url, title=title)
                if category:
                    label_type = category[0]
                elif re.search(r"brochure", label, re.I):
                    label_type = "Product Brochure"
                elif re.search(r"catalog", label, re.I):
                    label_type = "Catalog"
                elif model_page:
                    label_type = "Package Insert"
                else:
                    label_type = "Unknown"
                results.setdefault(url, {
                    "url": url, "title": title, "category": label_type,
                    "confidence": "manufacturer product family" if is_family_document else "manufacturer site",
                    "manufacturer": manufacturer,
                })
        if results:
            break
    return sorted(results.values(),
                  key=lambda item: rank_manual(f"{item['category']} {item['title']}"))[:20]


def profile_documents(profile, manufacturer, model, model_match, session):
    from images_documents.oem_api_profile import OemApiProfile
    from images_documents.oem_api_search import normalize
    from images_documents.classification import classify_document

    if isinstance(profile, OemApiProfile):
        extra_terms = profile.candidate_terms(model, model) if profile.candidate_terms else []
        terms = dict.fromkeys([model, *(extra_terms or [])])
        candidates = (
            (row, profile.match_result(normalize(term), row, term=term))
            for term in terms for row in profile.search_term(session, term)
        )
    else:
        device = {"model_number": model, "model_name": model, "oem_name": manufacturer}
        candidates = ((row, profile.match_candidate(device, row))
                      for row in profile.discover_candidates(session))
    results = {}
    for row, match in candidates:
        if not match:
            continue
        title = profile.doc_title(row) or ""
        record = {"document_id": profile.doc_id(row), "title": title,
                  "matched_value": match.get("matched_value") if isinstance(match, dict) else match[1]}
        record.update(profile.extra_fields(row))
        build_url = profile.build_reference_url or profile.build_source_url
        if not build_url:
            continue
        url = build_url(record)
        if not url or urlsplit(url).scheme not in ("http", "https"):
            continue
        # Family-search results must still identify the requested model.
        if not any(model_match.search(unquote(str(value or "")))
                   for value in (title, url, record["matched_value"], row.get("found_on_url"))):
            continue
        category = classify_document(url=url, title=title)
        results.setdefault(url, {
            "url": url, "title": title, "category": category[0] if category else "Unknown",
            "confidence": "manufacturer site", "manufacturer": manufacturer,
        })
        if len(results) >= profile.max_matches_per_device:
            break
    return list(results.values())


def web_documents(manufacturer, model, model_match, domains=()):
    """Search the open web (DuckDuckGo Lite, ``filetype:pdf``) for model documents.

    Uses the repo's own per-device DDG-Lite search in
    ``images_documents/oem_domain/document_search.py`` through a headless
    scrapling session, then keeps hits that classify as real documents and
    whose title/URL mention the model. Network side effect: launches a headless
    browser and issues one or two DDG-Lite queries.

    Args:
        manufacturer: brand text typed by the user (may be empty).
        model: model text typed by the user.
        model_match: compiled regex a hit must satisfy.
        domains: confirmed OEM domains; hits on them are marked manufacturer site.
    Returns:
        List of document dicts (may be empty).
    """
    from scrapling.engines._browsers._stealth import StealthySession
    from document_search import classify_and_filter_hits, search_device_documents_ddg_lite

    session = StealthySession(headless=True, max_pages=1)
    session.start()
    documents = {}
    try:
        hits = search_device_documents_ddg_lite(session, manufacturer or model, model, max_results=16)
        classified = {row["url"]: row.get("document_category")
                      for row in classify_and_filter_hits(hits, 0, manufacturer or model, model)}
        for url, raw_title in hits:
            title = re.sub(r"^PDF\s+", "", raw_title or "").strip()
            path = unquote(urlsplit(url).path)
            if not model_match.search(f"{title} {path}"):
                continue
            # Unclassified hits are kept only when they are PDFs naming the model.
            category = classified.get(url) or ("PDF document" if path.lower().endswith(".pdf") else None)
            if not category:
                continue
            host = (urlsplit(url).hostname or "").removeprefix("www.")
            on_oem = any(host == d or host.endswith("." + d) for d in domains)
            documents.setdefault(url, {
                "url": url, "title": title, "category": category,
                "confidence": "manufacturer site" if on_oem else "live web candidate",
                "manufacturer": manufacturer,
            })
    finally:
        try:
            session.close()
        except Exception:
            pass
    return list(documents.values())


def fda_documents(manufacturer, model, model_match):
    """Find public FDA clearance records when other sources yield nothing."""
    from requests import RequestException, get

    def phrase(value):
        return " ".join(re.findall(r"[^\W_]+", value))

    maker = phrase(manufacturer)
    if not maker:
        return []
    query = f'device_name:"{phrase(model)}" AND applicant:"{maker}"'
    try:
        response = get("https://api.fda.gov/device/510k.json",
                       params={"search": query, "limit": 12}, timeout=2.5)
        response.raise_for_status()
        records = response.json().get("results", [])
    except (RequestException, ValueError):
        return []

    manufacturer_match = exact_phrase(manufacturer)
    candidates = [
        row for row in records
        if model_match.match(row.get("device_name", ""))
        and manufacturer_match.search(row.get("applicant", ""))
        and re.fullmatch(r"K[0-9]{6}", row.get("k_number", ""))
    ]
    candidates.sort(key=lambda row: not model_match.fullmatch(row["device_name"]))

    record_base = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm"
    return [
        {
            "url": f"{record_base}?ID={row['k_number']}",
            "title": f"{row['device_name']} ({row['k_number']})",
            "category": "FDA 510(k) Clearance Record", "confidence": "FDA database",
            "manufacturer": row["applicant"],
        }
        for row in candidates[:3]
    ]


def family_pattern(model):
    """Return a looser regex for a model whose full name may not appear verbatim.

    Drops trailing tokens ("Voluson S10 T22" -> "Voluson S10") until a family
    name with at least one letter-bearing token and 4+ characters remains.

    Args:
        model: the typed model text.
    Returns:
        (family text, compiled pattern), or (None, None) when no shorter name exists.
    """
    tokens = re.findall(r"[^\W_]+", model, re.UNICODE)
    while len(tokens) > 1:
        tokens.pop()
        family = " ".join(tokens)
        if len(family) >= 4 and re.search(r"[A-Za-z]", family):
            return family, exact_phrase(family)
    return None, None


def normalize_query(manufacturer, model):
    """Split a pasted "model by manufacturer" and drop a repeated brand prefix.

    Args:
        manufacturer: typed manufacturer, may be empty.
        model: typed model, may include the brand.
    Returns:
        (manufacturer, model) cleaned.
    """
    from registry import normalize

    parts = re.split(r"\s+by\s+", model, maxsplit=1, flags=re.I)
    if len(parts) == 2 and all(re.search(r"[^\W_]", part) for part in parts):
        by_model, by_maker = parts
        if not manufacturer or normalize(manufacturer) == normalize(by_maker):
            manufacturer, model = by_maker.strip(), by_model.strip()
    if manufacturer and re.search(r"[^\W_]", manufacturer):
        brand = exact_phrase(manufacturer).pattern
        trimmed = re.sub(rf"^{brand}[\s,:-]+|[\s,:-]+{brand}$", "", model, flags=re.I).strip()
        if re.search(r"[^\W_]", trimmed):
            model = trimmed
    return manufacturer, model


def make_session(budget):
    """Create a ``requests.Session`` whose every request stops at a deadline.

    Args:
        budget: seconds from now after which requests raise ``Timeout``.
    Returns:
        A new session (one per thread; sessions are not shared across stages).
    """
    from requests import Session, Timeout

    class BudgetSession(Session):
        deadline = monotonic() + budget

        def request(self, method, url, **kwargs):
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                raise Timeout("Manufacturer lookup budget expired")
            kwargs["timeout"] = min(3.5, remaining)
            return super().request(method, url, **kwargs)

    return BudgetSession()


def build_stages(manufacturer, model, model_match, resolution, relaxed=False):
    """List (name, callable) lookups that apply to this query.

    Every registered profile that matches the manufacturer becomes its own
    stage, plus the vendor hub, GE planning page, OEM WordPress media API, OEM
    sitemap, Internet Archive,
    open-web and FDA stages. Each callable takes no arguments and returns a list
    of document dicts; failures are handled by the runner.

    Args:
        manufacturer: cleaned manufacturer text.
        model: cleaned model text.
        model_match: regex documents must satisfy.
        resolution: ``registry.Resolution`` for the manufacturer.
        relaxed: True on the family-name second pass (skips slow generic stages).
    Returns:
        List of (stage name, zero-argument callable).
    """
    from registry import normalize

    maker = MAKER_ALIASES.get(normalize(manufacturer), normalize(manufacturer))
    stages = []
    looks_ge = resolution.key == "gehealthcare" or (
        not manufacturer and re.match(r"SIGNA\b", model, re.I))
    if looks_ge and not relaxed:
        stages.append(("GE planning pages", lambda: ge_documents(model_match)))

    for profile in resolution.profiles:
        stages.append((f"profile {profile.name}",
                       lambda p=profile: profile_documents(
                           p, manufacturer, model, model_match, make_session(12))))
    if maker in DOCUMENT_HUBS or maker == "philips":
        stages.append((f"{maker} document hub",
                       lambda: hub_documents(maker, manufacturer, model, model_match, make_session(12))))
    from canon_source import canon_documents, is_canon
    if is_canon(resolution.key):
        stages.append(("Canon product pages",
                       lambda: canon_documents(manufacturer, model_match, lambda: make_session(12))))
    if resolution.domains:
        from sitemap_source import sitemap_documents
        from wordpress_source import wordpress_apis, wordpress_documents
        for domain in resolution.domains[:2]:
            media_url = wordpress_apis().get(domain)
            if media_url:
                stages.append((f"WordPress {domain}",
                               lambda u=media_url: wordpress_documents(
                                   u, manufacturer, model, model_match, make_session(12))))
            stages.append((f"sitemap {domain}",
                           lambda d=domain: sitemap_documents(
                               manufacturer, model, model_match, make_session(12), domain=d)))
    if not relaxed:
        from archive_source import search_archive
        stages.append(("Internet Archive", lambda: search_archive(manufacturer, model)))
        stages.append(("open web (DuckDuckGo)",
                       lambda: web_documents(manufacturer, model, model_match, resolution.domains)))
        if manufacturer:
            stages.append(("FDA 510(k)", lambda: fda_documents(manufacturer, model, model_match)))
    return stages


def run_stages(stages, deadline, soft_seconds=8, enough=3):
    """Run stages in parallel threads and gather whatever finishes by the deadline.

    Whole-site crawl profiles can take the full budget, so once ``soft_seconds``
    have passed and at least ``enough`` documents are in hand, the remaining
    stages are abandoned (reported as timeout) instead of holding the response.

    Args:
        stages: list from ``build_stages``.
        deadline: ``monotonic()`` value after which unfinished stages are abandoned.
        soft_seconds: seconds after which a partial result may be returned.
        enough: document count that allows returning after ``soft_seconds``.
    Returns:
        (documents, report) where report lists ``{stage, status, count, seconds}``
        for every stage (status: ok, error, or timeout).
    """
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    if not stages:
        return [], []
    def timed(fn):
        t0 = monotonic()
        return fn(), round(monotonic() - t0, 1)

    pool = ThreadPoolExecutor(max_workers=min(len(stages), 12))
    started = monotonic()
    futures = {pool.submit(timed, fn): (name, started) for name, fn in stages}
    done, pending, found_so_far = set(), set(futures), 0
    while pending:
        now = monotonic()
        if now >= deadline or (now - started >= soft_seconds and found_so_far >= enough):
            break
        limit = deadline - now
        if found_so_far >= enough:
            limit = min(limit, max(0.1, started + soft_seconds - now))
        finished, pending = wait(pending, timeout=limit, return_when=FIRST_COMPLETED)
        for future in finished:
            done.add(future)
            if future.exception() is None:
                found_so_far += len(future.result()[0] or [])
    pool.shutdown(wait=False, cancel_futures=True)
    documents, report = [], []
    for future in done:
        name, t0 = futures[future]
        seconds = round(monotonic() - t0, 1)
        try:
            found, seconds = future.result()
            found, status = found or [], "ok"
        except Exception as exc:  # one broken vendor must not sink the search
            print(f"{name}: {exc}", file=sys.stderr)
            found, status = [], "error"
        for doc in found:
            doc.setdefault("source", name)
        documents.extend(found)
        report.append({"stage": name, "status": status, "count": len(found),
                       "seconds": seconds})
    for future in pending:
        report.append({"stage": futures[future][0], "status": "timeout", "count": 0,
                       "seconds": round(monotonic() - started, 1)})
    return documents, report


def drop_dead_links(documents, deadline):
    """Remove direct PDF links that return 404/410, keeping everything else.

    Bot-gated hosts (403/429), timeouts and non-PDF reference URLs are kept so a
    transient block never hides a real result.

    Args:
        documents: list of document dicts.
        deadline: ``monotonic()`` cutoff for the whole check.
    Returns:
        The list without confirmed-dead PDF links.
    """
    from concurrent.futures import ThreadPoolExecutor, wait
    import requests

    def dead(url):
        try:
            r = requests.get(url, stream=True, timeout=3, headers={"Range": "bytes=0-0"})
            r.close()
            return r.status_code in (404, 410)
        except requests.RequestException:
            return False

    targets = {d["url"] for d in documents
               if urlsplit(d["url"]).path.lower().endswith(".pdf")
               and d.get("confidence") != "FDA database"}
    if not targets:
        return documents
    pool = ThreadPoolExecutor(max_workers=min(len(targets), 10))
    futures = {pool.submit(dead, url): url for url in targets}
    done, _ = wait(futures, timeout=max(0.1, deadline - monotonic()))
    pool.shutdown(wait=False, cancel_futures=True)
    gone = {futures[f] for f in done if f.result()}
    return [d for d in documents if d["url"] not in gone]


def search_documents(manufacturer, model, with_report=False):
    """Find documents for any manufacturer and model using every repo source.

    Resolves the manufacturer to all matching profiles and website domains,
    runs every applicable lookup concurrently (about 18 seconds budget), and
    returns validated, de-duplicated, ranked results. If nothing matches the full
    model name, it retries the profile/hub/sitemap stages with a looser family
    name (e.g. "Voluson S10") and labels those results "family match".

    Args:
        manufacturer: manufacturer text; may be empty for a model-only search.
        model: model text.
        with_report: also return the per-stage report.
    Returns:
        List of document dicts, or (list, report) when ``with_report`` is true.
    Side effects:
        HTTP requests to vendor sites, archive.org, DuckDuckGo and the FDA API.
    """
    from registry import resolve

    manufacturer, model = normalize_query(manufacturer, model)
    resolution = resolve(manufacturer)
    model_match = exact_phrase(model)
    start = monotonic()
    docs, report = run_stages(build_stages(manufacturer, model, model_match, resolution),
                              start + 17)
    variant = None
    if not docs:
        family, family_match = family_pattern(model)
        if family:
            # Tokens dropped from the family name ("T22") rank variant documents first.
            variant = [t for t in re.findall(r"[^\W_]+", model)[len(family.split()):]]
            more, more_report = run_stages(
                build_stages(manufacturer, family, family_match, resolution, relaxed=True),
                min(monotonic() + 8, start + 21))
            for doc in more:
                doc["confidence"] = "family match · " + doc.get("confidence", "")
            docs, report = more, report + more_report
    unique = {}
    for doc in docs:
        unique.setdefault(doc["url"], doc)
    docs = drop_dead_links(list(unique.values()), start + 22)
    def mentions_variant(doc):
        label = f"{doc.get('title', '')} {doc['url']}".casefold()
        return bool(variant) and all(t.casefold() in label for t in variant)

    docs.sort(key=lambda d: (not mentions_variant(d) if variant else False,
                             d.get("confidence") == "FDA database",  # records, not manuals
                             rank_manual(f"{d.get('category', '')} {d.get('title', '')}"),
                             d.get("confidence", "").startswith("family"),
                             d.get("confidence") == "live web candidate"))
    docs = docs[:40]
    return (docs, report) if with_report else docs


if __name__ == "__main__":
    import os

    # Profiles and libraries print progress to stdout; keep stdout for the JSON only.
    real_stdout, sys.stdout = sys.stdout, sys.stderr
    documents_found, stage_report = search_documents(*sys.argv[1:3], with_report=True)
    real_stdout.write(json.dumps({"documents": documents_found, "report": stage_report}))
    real_stdout.flush()
    sys.stderr.flush()
    # Abandoned stage threads (stuck browsers/requests) must not delay exit.
    os._exit(0)
