# Doc Search: how the live search works, and how to make it better

_Status as of 2026-12-02. Code: `docsearch/server.py`, `docsearch/search.py`,
`docsearch/registry.py`, `docsearch/static/index.html`._

Doc Search is a local web page (http://127.0.0.1:8765) where you type a **model** (and optionally a
**manufacturer**) and get live links to manuals, IFUs, service manuals, brochures and other documents.
Every search is live: it calls the vendors' own APIs and sites, archives and the open web at the
moment you search. It does not read the database.

Start it from the repository root (after `make setup`):

```sh
make run      # or: .venv/bin/python docsearch/server.py, then open http://127.0.0.1:8765
```

---

## 1. The big picture

```mermaid
flowchart LR
    U[User in browser<br/>model + manufacturer] -->|GET /api/live-search| S[server.py<br/>local HTTP server]
    S -->|cache hit < 10 min| U
    S -->|spawn subprocess<br/>same interpreter| W[search.py<br/>search worker]
    W --> R[registry.py<br/>resolve manufacturer]
    R -->|~650 profiles| P[(PROFILES registry<br/>lib/images_documents/.../profiles)]
    R -->|domains| C[(OEM website CSV<br/>data/oem_websites.csv)]
    W --> ST{Parallel stages}
    ST --> A1[Vendor profiles<br/>Tier 1 API / Tier 2 crawl]
    ST --> A2[Vendor document hubs<br/>Philips, Stryker, Hologic, Fresenius]
    ST --> A3[GE site-planning page]
    ST --> A4[OEM sitemap crawl]
    ST --> A8[OEM WordPress media API]
    ST --> A9[Canon product pages]
    ST --> A5[Internet Archive manuals]
    ST --> A6[Open web<br/>DuckDuckGo Lite filetype:pdf]
    ST --> A7[FDA 510k records]
    A1 & A2 & A3 & A4 & A5 & A6 & A7 & A8 & A9 --> M[Merge, validate,<br/>drop dead links, rank]
    M -->|JSON documents + report| S --> U
```

## 2. One search, step by step

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Page as index.html
    participant Server as server.py
    participant Worker as search.py
    participant Registry as registry.py
    participant Sources as Vendor APIs / sites / web

    User->>Page: "Voluson S10 T22", "GE"
    Page->>Server: GET /api/live-search?model=...&manufacturer=...
    alt same search in last 10 minutes
        Server-->>Page: cached result
    else new search (max 3 at once)
        Server->>Worker: run subprocess (35 s hard kill)
        Worker->>Worker: clean query ("X by Y", brand prefix)
        Worker->>Registry: resolve("GE")
        Registry-->>Worker: profiles [ge_healthcare], domains [gehealthcare.com]
        par every applicable stage, own thread
            Worker->>Sources: GE docportal API, GE planning page,<br/>sitemap, archive, DuckDuckGo, FDA
        end
        Sources-->>Worker: candidates (0 for full model name)
        Worker->>Sources: retry profiles/hubs/sitemap with family "Voluson S10"
        Sources-->>Worker: 5 GE documents
        Worker->>Worker: dedupe, drop 404 PDFs, rank (variant BT22 first)
        Worker-->>Server: {documents, report}
        Server-->>Page: JSON
    end
    Page-->>User: result list + "Sources searched" panel
```

## 3. How the manufacturer is resolved

`registry.resolve()` turns free text into everything the repo knows about that OEM.

```mermaid
flowchart TD
    I["Typed manufacturer<br/>e.g. 'GE Ultrasound Korea Ltd.'"] --> N["normalize()<br/>lowercase, strip accents,<br/>punctuation, Inc/Ltd/GmbH..."]
    N --> AL{Alias table?}
    AL -->|yes| K1["'gehealthcare'"]
    AL -->|no| K2[key as is]
    K1 & K2 --> X["Exact key match<br/>+ prefix match either way<br/>(both keys ≥ 5 chars)"]
    X --> PR["Profiles from:<br/>• hand-written profiles (ge_healthcare, siemens…)<br/>• tier2_batch_profiles (291)<br/>• tier2_gap_fill_profiles (102)<br/>• wordpress_batch_profiles (172)"]
    X --> DO["Domains from:<br/>• tier2 config rows<br/>• data/oem_websites.csv<br/>(exact name wins over prefix,<br/>so Zimmer Biomet ≠ Zimmer Group)"]
    PR --> OUT[Resolution: key, profiles API-first, domains]
    DO --> OUT
```

Examples (real output):

| Typed | Profiles found | Domains |
|---|---|---|
| `GE` | `ge_healthcare` | gehealthcare.com |
| `GE Ultrasound Korea Ltd.` | `ge_healthcare` | gehealthcare.com |
| `Siemens Healthineers` | `siemens` | (none in CSV) |
| `Zimmer Biomet` | `zimmer` | zimmerbiomet.com |
| `Hologic` | `tier2_1718` | hologic.com |
| `Nihon Kohden` | none | nihonkohden.com |
| `Acme` | none | none |

## 4. The stages

| Stage | What it does | Runs when | Typical time |
|---|---|---|---|
| **Profile `<name>`** | Calls the repo's vendor profile. Tier 1 = vendor JSON search API (`search_term` + `match_result`). Tier 2 = crawls the vendor site once and matches locally. | A profile matched the manufacturer | 0.3–3 s (API); crawl profiles can run past 8 s |
| **Vendor document hub** | Parses public document index pages | Philips, Stryker, Hologic, Fresenius | 0.2–2 s |
| **GE planning pages** | GE site-planning table (pre-installation, planning drawings) | GE or a `SIGNA…` model | ~1 s |
| **WordPress `<domain>`** | Searches the OEM's public WordPress media API for files naming the model | OEM domain is in `data/wordpress_apis.csv` | 0.4–3 s |
| **Canon product pages** | Follows Canon Medical product pages to brochure downloads | Canon / Toshiba Medical | ~1 s |
| **Sitemap `<domain>`** | Reads the OEM sitemap, opens model-named pages, extracts document links | OEM domain known | ~1 s |
| **Internet Archive** | `archive.org` manuals collections by model (+ maker) | Always (first pass) | ~0.5 s |
| **Open web (DuckDuckGo)** | Repo's DDG-Lite `filetype:pdf` search in a headless scrapling browser | Always (first pass) | ~2.5 s |
| **FDA 510(k)** | openFDA clearance records matching device name + applicant | Manufacturer given | ~0.7 s |

### Timing rules

```mermaid
flowchart LR
    T0([start]) --> RUN[All stages in parallel threads]
    RUN --> Q{8 s passed AND ≥ 3 docs?}
    Q -->|yes| STOP[Return now, mark slow stages 'timeout']
    Q -->|no| H{17 s passed?}
    H -->|no| RUN
    H -->|yes| STOP
    STOP --> F{0 docs?}
    F -->|yes| FAM[Family-name retry<br/>profiles/hubs/sitemaps, ≤ 8 s]
    F -->|no| V
    FAM --> V[Dead-link check on PDFs<br/>until 22 s]
    V --> OUT([JSON])
```

The server kills a worker that runs past 35 s, so a stuck vendor can never hang the page.

## 5. Validation and ranking

1. **Model must appear.** Each candidate's title, URL path or matched product field must contain the
   model as a whole phrase (`matching.exact_phrase`: letters/digits in order, any punctuation in between,
   so `WS-960P` = `WS 960P` = `ws960p`).
2. **Must be a document.** Web hits go through `images_documents.classification.classify_document` (in `lib/`).
   An unclassified hit is kept only if it is a PDF that names the model ("PDF document").
3. **Dead links dropped.** Direct `.pdf` links answering 404/410 are removed. Timeouts and bot blocks
   (403/429) are kept so a temporary block never hides a real document.
4. **Ranking**, in order:
   1. names the variant on a family match (e.g. `BT22` for `T22`)
   2. not an FDA record (FDA records go last)
   3. pre-installation / site planning, then installation / service / technical data, then everything else
   4. exact match before family match
   5. manufacturer site before third-party web copies

Confidence labels shown on each result:

| Label | Meaning |
|---|---|
| `manufacturer site` | Found on the OEM's own site or API |
| `family match · …` | Found via the shortened family name; check that it covers your variant |
| `live web candidate` | Third-party copy found on the open web (resellers, service sites) |
| `Internet Archive · archived copy` | Archived scan on archive.org |
| `FDA database` | 510(k) clearance record, not a manual |

---

## 6. Demonstration (live runs, 2026-12-01)

### 6.1 Results across OEMs

| Manufacturer / model | Time | Docs | Answered by |
|---|---|---|---|
| GE / Voluson S10 T22 | 3.1 s | 5 | profile `ge_healthcare` (family match) |
| GE / SIGNA Explorer | ~2 s | 18 | GE planning pages, `ge_healthcare`, open web |
| Philips / Azurion | ~2 s | 18 | profile `philips`, Philips hub, open web, FDA |
| Siemens Healthineers / Somatom Force | ~4 s | 14 | profile `siemens`, open web |
| Hologic / Panther | 8.7 s | 33 | Hologic hub, open web, FDA |
| Stryker / LIFEPAK 15 | 9.6 s | 27 | Stryker hub, open web |
| Baxter / Spectrum IQ | ~4 s | 8 | profile `baxter`, open web, FDA |
| Midmark / Ritter 223 | 12.6 s | 2 | open web |
| Cepheid / GeneXpert | ~2 s | 15 | profile `cepheid`, open web |
| Dentsply Sirona / Primescan | ~2 s | 15 | profile `dentsply`, open web, FDA |
| Zimmer Biomet / Persona | 6.4 s | 10 | open web, FDA |
| Mindray / BeneHeart D3 | ~2 s | 8 | open web |
| Olympus / CV-190 | 3.6 s | 4 | open web |
| Fresenius / 2008T | 3.4 s | 20 | Fresenius hub, open web, FDA |
| Medtronic / LifePak 12 | 3.9 s | 13 | Internet Archive, open web, FDA |
| Welch Allyn / Connex Spot Monitor | 3.2 s | 11 | open web, FDA |
| (model only) / Revolution CT | ~2 s | 6 | open web |
| Nihon Kohden / WS-960P | 2 s | 0 | nothing online names this model |
| Acme / XZ-99999 (fake) | 2 s | 0 | correct: no false positives |

Before this work the same first 15 queries returned results for **6/15**. They now return results for **13/15**,
and the two empty ones are expected (no public document / fake model).

### 6.2 Walk-through: GE Voluson S10 T22

1. Registry: `GE` → alias `gehealthcare` → profile `ge_healthcare`, domain `gehealthcare.com`.
2. First pass, 6 stages in parallel. Nobody has a document titled "Voluson S10 T22" (GE calls the variant **BT22**), so all return 0.
3. Family retry with `Voluson S10`: the GE docportal API returns 15 rows. Matching uses GE's
   `productSystemName` field (e.g. `UL VOLUSON S10 Expert BT22`), and links are GE's permanent
   "Copy Link" URLs (base64 `searchTerm` on the manuals page), never expiring signed links.
4. Ranking puts **"Voluson S10 BT18/BT22 General service Manual"** first because it names the variant.

### 6.3 Try it yourself

- Page: search, then open **Sources searched** to see each stage's count, time and timeouts.
- API: `curl "http://127.0.0.1:8765/api/search?manufacturer=GE&model=Voluson%20S10%20T22"`
- Worker only, no server:
  `.venv/bin/python docsearch/search.py "Stryker" "LIFEPAK 15"`
- Tests: `make test` (14 offline tests)

---

## 7. How to make it better

Ordered by expected gain per effort.

```mermaid
quadrantChart
    title Improvements: impact vs effort
    x-axis Low effort --> High effort
    y-axis Low impact --> High impact
    quadrant-1 Plan next
    quadrant-2 Do first
    quadrant-3 Nice to have
    quadrant-4 Reconsider
    "Pre-built crawl cache": [0.35, 0.85]
    "Second web engine": [0.25, 0.7]
    "GUDID model expansion": [0.45, 0.75]
    "Site-domain query": [0.15, 0.55]
    "Stream results": [0.4, 0.5]
    "PDF content check": [0.6, 0.65]
    "Feedback buttons": [0.3, 0.4]
    "LLM re-ranking": [0.75, 0.5]
    "Headless for gated sites": [0.8, 0.35]
```

### Do first

1. **Pre-built crawl cache for Tier 2 profiles.** The 411 crawl profiles crawl the whole vendor site
   every time, so big sites (Stryker `tier2_2507`, Hologic `tier2_1718`) always hit the 8 s cutoff and
   contribute nothing. Store each profile's `discover_candidates()` output (the repo already has the
   `oem_catalog_cache` pattern) and refresh it weekly with a scheduled job. Searches stay live against
   vendor APIs and the web, and crawl matching becomes instant.
2. **Second web engine.** The open web stage depends only on DuckDuckGo Lite, which throttles under load
   (this was measured in the original catalogue pipeline's bulk device search). Add `ddgs` (pip) or a self-hosted
   SearXNG as a fallback when DDG returns zero or errors. _Needs approval for the new dependency._
3. **`site:<oem domain>` query.** We already know the OEM domain for most manufacturers. A second DDG query
   `site:<domain> "<model>"` finds OEM PDFs that the generic query ranks below resellers.

### Plan next

4. **GUDID model expansion.** Users type marketing names ("Persona"); OEM documents often use catalog
   numbers, and vice versa. Look up the typed model in GUDID (already in the catalogue) to get
   brand name, model/version and catalog numbers, and search all of them. This would fix cases like
   WS-960P, where the documents exist under a different identifier.
5. **Stream results to the page.** Return each stage's documents as they arrive (Server-Sent Events)
   instead of waiting for the slowest stage. First results in ~1 s instead of 3–13 s.
6. **PDF content check.** For "live web candidate" and "family match" results, read the first pages
   (`lib/images_documents/images_documents/pdf_text.py`) and confirm the model or variant appears. This removes wrong-variant
   and wrong-device hits before the user sees them.

### Nice to have

7. **Feedback buttons** ("right document" / "wrong device") stored locally, to measure precision and
   tune ranking with real data instead of guesses.
8. **More vendor hubs and aliases** as gaps are found. Add one line to `DOCUMENT_HUBS` or `_ALIASES`
   (e.g. Siemens has no domain in the website CSV today).
9. **LLM re-ranking** of the top 20 by title and snippet, for long result lists such as Hologic or Stryker.
10. **Headless browser for bot-gated vendor sites**, only where a site allows it, following the project's
    "no bot evasion" rule.

### Known limits today

- Tier 2 crawl profiles on large sites time out (see item 1).
- Family matches can include sibling models (e.g. other Voluson S10 software versions). They are
  labelled, and variant-named documents rank first.
- Open-web results include reseller copies, labelled `live web candidate`.
- The server is single-machine and loopback-only by design, with no authentication.
