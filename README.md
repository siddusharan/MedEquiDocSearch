---
title: MedEquiDocSearch
emoji: 📄
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
short_description: Live document search for medical equipment
---

# MedEquiDocSearch

A live document search for medical equipment. Type a model (and optionally a manufacturer)
and get links to manuals, IFUs, service manuals, site-planning guides, brochures and
regulatory records, gathered **live** from manufacturer APIs, manufacturer websites,
Internet Archive, the open web and the FDA.

It uses about 650 vendor-specific search profiles (Tier 1 JSON APIs such as GE, Siemens,
Philips and Baxter, and Tier 2 site-crawl or WordPress profiles), plus generic sources
for manufacturers without a profile.

---

## Quick start

Requirements: Python 3.12+ (tested on 3.14), macOS or Linux, internet access.

```sh
git clone https://github.com/siddusharan/MedEquiDocSearch.git
cd MedEquiDocSearch
make setup        # creates .venv, installs requirements, installs the headless browser
make run          # starts the server
```

Open **http://127.0.0.1:8765** and try `Voluson S10 T22` with manufacturer `GE`, or
`LIFEPAK 15` with `Stryker`. Searches take about 3 to 13 seconds. Open **Sources searched**
under the results to see what each source returned.

Without `make`:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/scrapling install          # downloads the headless browser used for web search
.venv/bin/python docsearch/server.py
```

## Other ways to use it

| What | Command |
|---|---|
| JSON API | `curl "http://127.0.0.1:8765/api/search?manufacturer=GE&model=Voluson%20S10%20T22"` |
| One search from the command line, no server | `.venv/bin/python docsearch/search.py "Stryker" "LIFEPAK 15"` |
| Different port | `.venv/bin/python docsearch/server.py --port 9000` |
| Tests (offline, 12 tests) | `make test` |

API response:

```json
{
  "documents": [
    {"url": "...", "title": "Voluson S10 BT18/BT22 General service Manual",
     "category": "Service Manual", "confidence": "family match · manufacturer site",
     "manufacturer": "GE", "source": "profile ge_healthcare"}
  ],
  "report": [{"stage": "profile ge_healthcare", "status": "ok", "count": 5, "seconds": 0.3}],
  "fallback": [{"label": "pre-installation manual", "url": "https://www.google.com/search?..."}]
}
```

## How it works (short version)

1. **Resolve the manufacturer** (`docsearch/registry.py`). The typed name is matched against every
   registered vendor profile and the OEM website list in `data/oem_websites.csv`, including
   aliases such as "GE", "GE Ultrasound Korea" and "Siemens Healthineers".
2. **Search every applicable source in parallel** (`docsearch/search.py`): vendor profiles,
   vendor document hubs, the GE site-planning page, OEM sitemaps, Internet Archive,
   DuckDuckGo Lite `filetype:pdf` and FDA 510(k).
3. **Family retry.** If nothing names the full model, it retries with the family name
   ("Voluson S10 T22" becomes "Voluson S10"). Those results are labelled *family match*.
4. **Validate and rank.** The model must appear in the title, URL or vendor product field.
   Results must be real documents, and dead PDF links are dropped. Planning, installation and
   service manuals rank first, FDA records last.

There is a full explanation with Mermaid diagrams, a walk-through, measured results and a
prioritised improvement list in **[docs/how-it-works.md](docs/how-it-works.md)**.

## Project structure

```
MedEquiDocSearch/
├── README.md                 this file
├── Makefile                  setup / run / test shortcuts
├── Dockerfile                container image (Hugging Face Spaces or any Docker host)
├── .github/workflows/        tests on every push; mirror to Hugging Face Space
├── requirements.txt          pinned Python dependencies
├── docsearch/                the application
│   ├── server.py             local HTTP server (page + /api/search), cache, concurrency limit
│   ├── search.py             search worker: stages, parallel runner, validation, ranking
│   ├── registry.py           manufacturer -> vendor profiles + OEM domains
│   ├── archive_source.py     Internet Archive manuals source
│   ├── sitemap_source.py     OEM sitemap crawl source
│   ├── matching.py           shared paths, phrase matching, ranking; puts lib/ on sys.path
│   └── static/index.html     the web page
├── lib/                      bundled search libraries (see lib/README.md)
│   ├── images_documents/     vendor profiles, classification, discovery crawlers,
│   │                         oem_domain/document_search.py (DuckDuckGo Lite)
│   ├── common/               shared config, web helpers, throttling
│   ├── cost/                 matching/scoring helpers imported by the libraries
│   └── platform_approach/    generic WordPress REST engine used by batch profiles
├── data/
│   └── oem_websites.csv      OEM name -> confirmed website domain (9,255 rows)
├── docs/
│   ├── how-it-works.md       architecture, diagrams, demo, improvement roadmap
│   └── adding-a-vendor.md    how to add a profile, hub or alias
└── tests/                    offline pytest suite
```

## Deploy free on Hugging Face Spaces

Hugging Face Spaces runs this repo's `Dockerfile` for free (2 vCPU, 16 GB RAM, outbound internet).
A Space sleeps after 48 hours without visitors and wakes on the next visit in about a minute.

One-time setup:

1. Create a free account at https://huggingface.co, then **New Space**:
   - SDK **Docker**, template **Blank**, hardware **CPU basic (free)**.
   - Visibility **Private** (only you, after logging in to Hugging Face) or **Public**.
2. In the Space, open **Settings → Variables and secrets** and add a secret
   `DOCSEARCH_PASSWORD` if the Space is public.
3. Create a Hugging Face access token with **write** permission (Settings → Access Tokens).
4. In this GitHub repo, open **Settings → Secrets and variables → Actions**:
   - **Secret** `HF_TOKEN` = that token
   - **Variable** `HF_SPACE` = `<hf-username>/<space-name>`
5. Run **Actions → Deploy to Hugging Face Space → Run workflow**, or push to `main`.

After that, every push to `main` redeploys. The site is at
`https://<hf-username>-<space-name>.hf.space`. Open that direct URL, not the huggingface.co page:
the password prompt does not appear inside the embedded frame.

The same image runs on any Docker host:

```sh
docker build -t medequidocsearch .
docker run -p 7860:7860 -e DOCSEARCH_PASSWORD=change-me medequidocsearch
```

## Configuration

Nothing is required. Optional environment variables:

| Variable | Default | Used for |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address (`0.0.0.0` in the Docker image) |
| `PORT` | `8765` | Listen port (`7860` in the Docker image) |
| `DOCSEARCH_PASSWORD` | unset | When set, the site asks for this password (any username). Use it when the site is public. |
| `OPENFDA_API_KEY` | unset | Higher openFDA rate limits for the FDA 510(k) stage |

The bundled libraries also read database and S3 variables (`DB_*`, `S3_BUCKET`) for their original
batch pipelines. MedEquiDocSearch never uses them.

## Limits

- **Public deployments.** Set `DOCSEARCH_PASSWORD` (or keep the Space private). Every search makes
  outbound requests to vendor sites and the open web, so an open URL can be abused.
- **Large site crawls.** Tier 2 crawl profiles on big sites (Stryker, Hologic) usually stop at the
  8-second soft cutoff. Other sources still answer for those vendors.
- **Family matches** may include sibling variants. They are labelled, and documents naming the
  variant rank first.
- **Open-web results** include third-party copies, labelled `live web candidate`.
- **Vendor terms.** Results link to documents hosted by manufacturers and third parties. Respect
  each site's terms when downloading or redistributing documents.

## Contributing

See [docs/adding-a-vendor.md](docs/adding-a-vendor.md). Run `make test` before opening a pull request.
