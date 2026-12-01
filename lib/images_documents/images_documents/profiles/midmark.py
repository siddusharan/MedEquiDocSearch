"""
Midmark Corporation (oem_id 7034) OemCrawlProfile -- Tier 2 (no per-query
JSON search API; crawl once). Discovered live 2026-08-19.

## The scout's "unlabeled same-origin JSON endpoint" was midmark.com's
## Sitefinity site (organizations/*.json APIs for its marketing pages),
## but the real document library lives on a separate subdomain

midmark.com/support -> /nav/service-support/product-manuals -> a 302
redirect to a wholly separate subdomain, technicallibrary.midmark.com,
which is a **MadCap Flare** compiled help site (client-side JS help
viewer, confirmed live by its `Data/HelpSystem.xml` /
`MadCapHelpSystem.js` fingerprint), not the vendor's main CMS at all.

MadCap Flare's own search (`Data/Search.js`) is a tiny, pre-stemmed
client-side index -- confirmed live it only carries 5 URLs, nowhere near
this site's real ~2800-topic catalog, so it is NOT usable as a document
search API (there's no server-side query endpoint behind it; the whole
point of a MadCap Flare "webhelp" build is that search runs in the
browser over a small pre-built index). What **is** usable, and real
same-origin JSON, is the site's full table of contents:

    GET https://technicallibrary.midmark.com/Data/Tocs/Online__OnlineTOC_Chunk{1..7}.js
    -> define({ '<topic-url>': {i: [...], t: ['<topic title>', ...], b: [...]}, ... })

(chunk 8 confirmed live to be present but empty/malformed -- 7 chunks
carry all real content). This is a JS object literal, not strict JSON
(unquoted keys, single-quoted strings) -- `_parse_js_object()` below is a
small hand-rolled recursive-descent parser for exactly this shape (no
JSON5 library available in this venv). Confirmed live: parsing all 7
chunks yields 2794 distinct topic URLs.

## Topics whose title ends in "PDFs" are the real per-product document
## index; other topics are prose/parts-list pages with no attachments

Confirmed live 2026-08-19 on several examples: a topic titled e.g.
"Midmark® Digital ECG User Guide PDFs" embeds direct links to
`../../PDF/<name>.pdf` (confirmed real PDFs -- `%PDF-` magic bytes,
`Content-Type: application/pdf`), often several dated revisions of the
same manual. A topic *without* "PDFs" in its title (e.g. the parent
overview topic, or a bare service parts-list table like
"9A104001 Urology Accessory") reliably has zero PDF links. Filtering the
2794-topic TOC down to titles containing "pdf" (case-insensitive) leaves
419 topics (confirmed live 2026-08-19) -- small enough to crawl each one
up front in `discover_candidates`, extracting every real PDF href per
topic, rather than treating the TOC title alone as the document (title
resolution happens once, in the single up-front crawl, not per device).

## Matching: model_name against the *topic* title (not the PDF filename)

Confirmed live against a 10-device real sample for this oem_id: the
catalog's model_name commonly names the exact Midmark product line word
for word ("Midmark Digital Spirometer", "Midmark® Intraoral Digital
Sensor", "Midmark® Digital ECG") while model_number is Midmark's internal
part number and essentially never appears in a topic title. So
`_candidate_terms` tries model_name first (stripped of the bare
"Midmark"/"Ritter" brand words, which alone match ~1/6 of the whole site
and would swamp every device with irrelevant hits -- confirmed live
"Midmark" alone matches 436/2794 topics), then falls back to
model_number only as a low-value last resort. Real-sample validation
(2026-08-19, 10 devices from catalog.device_details oem_id=7034): 6/10
found >=1 real PDF via this path.
"""
import json
import re
import requests

from common import config as common_config
from images_documents.classification import classify_document
from images_documents.matching_helpers import normalize as _normalize
from images_documents.matching_helpers import tokenize as _tokenize
from images_documents.oem_api_pipeline import download_pdf
from images_documents.oem_crawl_profile import OemCrawlProfile
from images_documents.results_paths import confirmed_matches_path

OEM_ID = 7034  # MIDMARK CORPORATION
OUT_PATH = confirmed_matches_path("midmark")

BASE_URL = "https://technicallibrary.midmark.com"
TOC_CHUNK_URL = BASE_URL + "/Data/Tocs/Online__OnlineTOC_Chunk{n}.js"
NUM_CHUNKS = 8  # confirmed live 2026-08-19 -- chunk 8 is empty/unparsable, harmless to skip
REQUEST_TIMEOUT = 15

# Brand/boilerplate words that alone are far too generic to count as a
# distinguishing match -- confirmed live "midmark" alone hits 436/2794
# topics, "ritter" (Midmark's other house brand) similarly broad.
GENERIC_TOKENS = {
    "midmark", "ritter", "system", "systems", "guide", "guides", "user",
    "installation", "service", "information", "pdf", "pdfs", "digital",
    "manual", "manuals", "the", "and", "for", "with", "kit", "kits",
    # Confirmed live 2026-08-19: broad enough across Midmark's own product
    # families that a bare shared hit on one of these alone produced
    # wrong-product matches in real-sample validation (e.g. a PREVA
    # IntraOral Dental X-ray device matching "Dental Chair Service Kits"
    # on "dental" alone; a PREVA cone-mount accessory matching "Wall Mount
    # Workstations" on "mount" alone) -- excluded so only a more specific
    # shared word can carry a token-overlap match.
    "dental", "chair", "mount", "wall", "workstation", "workstations",
    "spec", "specification", "specifications", "extension", "arm",
    "cone", "stud", "gray", "compliance", "conformance", "software",
    "accessory", "accessories",
}


def _parse_js_object(s):
    """Minimal recursive-descent parser for MadCap Flare's TOC chunk
    format -- a JS object literal with unquoted keys and single-quoted
    strings (not strict JSON), confirmed live to need this rather than
    json.loads. No JSON5 library is available in this project's venv."""
    i = [0]
    n = len(s)

    def skip_ws():
        while i[0] < n and s[i[0]] in " \t\n\r":
            i[0] += 1

    def parse_value():
        skip_ws()
        c = s[i[0]]
        if c == "{":
            return parse_obj()
        if c == "[":
            return parse_arr()
        if c in "'\"":
            return parse_str()
        return parse_num()

    def parse_str():
        quote = s[i[0]]
        i[0] += 1
        buf = []
        while s[i[0]] != quote:
            if s[i[0]] == "\\":
                buf.append(s[i[0] + 1])
                i[0] += 2
            else:
                buf.append(s[i[0]])
                i[0] += 1
        i[0] += 1
        return "".join(buf)

    def parse_num():
        start = i[0]
        while i[0] < n and s[i[0]] in "0123456789.-eE+":
            i[0] += 1
        return json.loads(s[start:i[0]])

    def parse_key():
        skip_ws()
        if s[i[0]] in "'\"":
            return parse_str()
        start = i[0]
        while s[i[0]] != ":":
            i[0] += 1
        return s[start:i[0]].strip()

    def parse_obj():
        i[0] += 1
        d = {}
        skip_ws()
        if s[i[0]] == "}":
            i[0] += 1
            return d
        while True:
            skip_ws()
            k = parse_key()
            skip_ws()
            i[0] += 1  # ':'
            v = parse_value()
            d[k] = v
            skip_ws()
            if s[i[0]] == ",":
                i[0] += 1
                continue
            i[0] += 1  # '}'
            break
        return d

    def parse_arr():
        i[0] += 1
        arr = []
        skip_ws()
        if s[i[0]] == "]":
            i[0] += 1
            return arr
        while True:
            arr.append(parse_value())
            skip_ws()
            if s[i[0]] == ",":
                i[0] += 1
                continue
            i[0] += 1  # ']'
            break
        return arr

    return parse_value()


def _fetch_toc(session):
    """Crawls all TOC chunks into one {topic_url: topic_title} map,
    deduped by url (a topic can repeat several times in the tree at
    different nesting depths with the same title -- confirmed live -- so
    only the first title seen is kept)."""
    entries = {}
    for n in range(1, NUM_CHUNKS + 1):
        try:
            resp = session.get(TOC_CHUNK_URL.format(n=n), timeout=REQUEST_TIMEOUT)
        except requests.RequestException:
            continue
        if resp.status_code != 200:
            continue
        body = resp.text.strip()
        if not body.startswith("define("):
            continue
        body = body[len("define("):-2]
        try:
            obj = _parse_js_object(body)
        except Exception:
            continue  # confirmed live: chunk 8 is malformed/empty, skipped harmlessly
        for url, meta in obj.items():
            titles = meta.get("t") or []
            if url not in entries and titles:
                entries[url] = titles[0]
    return entries


def _discover_candidates(session):
    """One-time crawl (per module docstring): resolves the TOC down to
    the 419 "*PDFs"-titled topics, fetches each once, and yields one
    candidate per real PDF link found on it."""
    toc = _fetch_toc(session)
    pdf_topics = {url: title for url, title in toc.items() if "pdf" in title.lower()}
    print(f"midmark: {len(toc)} TOC topics, {len(pdf_topics)} carry PDFs, crawling each once", flush=True)

    for topic_url, topic_title in pdf_topics.items():
        full_url = BASE_URL + topic_url
        try:
            resp = session.get(full_url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException:
            continue
        if resp.status_code != 200:
            continue
        for href in re.findall(r'href="([^"]+\.pdf[^"]*)"', resp.text, re.IGNORECASE):
            pdf_url = href.replace("../../PDF/", BASE_URL + "/PDF/")
            if not pdf_url.startswith("http"):
                continue
            filename = pdf_url.rsplit("/", 1)[-1]
            yield {
                "topic_url": full_url,
                "topic_title": topic_title,
                "pdf_url": pdf_url,
                "pdf_title": filename.rsplit(".", 1)[0].replace("%20", " "),
            }


def _stripped_name(model_name):
    """Drops the leading generic brand word(s) so a bare "Midmark"/
    "Ritter" match can't count -- see module docstring."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", model_name or "")
             if w.lower() not in GENERIC_TOKENS]
    return " ".join(words)


def _match_candidate(device, candidate):
    model_number, model_name = device["model_number"], device["model_name"]
    haystack = _normalize(candidate["topic_title"])

    stripped = _stripped_name(model_name)
    if stripped:
        norm_term = _normalize(stripped)
        if len(norm_term) >= 6 and norm_term in haystack:
            return {"search_term": stripped, "match_field": "topic_title", "matched_value": candidate["topic_title"]}

    device_tokens = (_tokenize(model_name) | _tokenize(model_number)) - GENERIC_TOKENS
    title_tokens = _tokenize(candidate["topic_title"]) - GENERIC_TOKENS
    shared = {t for t in (device_tokens & title_tokens) if len(t) >= 4}
    if shared:
        return {"search_term": f"token:{sorted(shared)[0]}", "match_field": "topic_title_token",
                "matched_value": candidate["topic_title"]}

    if model_number and model_number.strip():
        norm_num = _normalize(model_number)
        if len(norm_num) >= 5 and norm_num in haystack:
            return {"search_term": model_number, "match_field": "topic_title", "matched_value": candidate["topic_title"]}

    return None


def _doc_id(c):
    return c["pdf_url"]


def _doc_title(c):
    return c["pdf_title"]


def _extra_fields(c):
    return {"topic_url": c["topic_url"], "topic_title": c["topic_title"], "pdf_url": c["pdf_url"]}


def _build_source_url(m):
    return m["pdf_url"]


def _download(m, session):
    return download_pdf(m["pdf_url"], session=session, headers=common_config.SHARED_HTTP_HEADERS, timeout=30)


def _classify(m):
    result = classify_document(url=m["pdf_url"], title=m.get("topic_title") or m.get("title"))
    return result[0] if result else "User Manual"


def _s3_key_for(m):
    return m["pdf_url"].rsplit("/", 1)[-1]


PROFILE = OemCrawlProfile(
    name="midmark",
    oem_ids=[OEM_ID],
    out_path=OUT_PATH,
    discover_candidates=_discover_candidates,
    match_candidate=_match_candidate,
    doc_id=_doc_id,
    doc_title=_doc_title,
    extra_fields=_extra_fields,
    checkpoint_every=50,
    max_matches_per_device=10,
    build_source_url=_build_source_url,
    download=_download,
    classify=_classify,
    s3_key_for=_s3_key_for,
    classification_method="midmark_technicallibrary_toc_crawl",
    default_s3_prefix="midmark",
)
