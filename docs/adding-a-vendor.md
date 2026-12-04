# Adding a vendor, hub or alias

There are five ways to improve coverage for a manufacturer. They are listed from smallest to largest change.

## 1. Add an alias (users type a name the registry does not know)

Edit `_ALIASES` in `docsearch/registry.py`. Keys and values are **normalized** names: lowercase,
letters and digits only, with corporate suffixes (Inc, Ltd, GmbH...) removed.

```python
_ALIASES = {
    ...
    "bd": "beckmancoulter",          # example only
}
```

Check it:

```sh
.venv/bin/python -c "import sys; sys.path.insert(0,'docsearch'); import registry; print(registry.resolve('BD'))"
```

## 2. Add a website domain (no profile, but the OEM has a site)

Append a row to `data/oem_websites.csv` (`oem_name,domain`). The sitemap stage and the domain
labelling on web results use it immediately.

## 3. Add a public document hub (vendor has a document index page)

Add the vendor's normalized key and hub URL(s) to `DOCUMENT_HUBS` in `docsearch/search.py`. The
hub stage downloads the page, extracts document links (`extract_document_links`) and keeps links
whose title or URL contains the model.

```python
DOCUMENT_HUBS = {
    ...
    "examplemedical": ("https://www.examplemedical.com/support/documents",),
}
```

## 4. Write a vendor profile (vendor has a search API or a crawlable document library)

Profiles live in `lib/images_documents/images_documents/profiles/` and register themselves in
`profiles/__init__.py`. Two shapes are available:

| Shape | Use when | Key callables |
|---|---|---|
| `OemApiProfile` (Tier 1) | The vendor has a JSON search API | `search_term(session, term)`, `match_result(norm_term, row, term=None)`, `build_reference_url` or `build_source_url` |
| `OemCrawlProfile` (Tier 2) | No API, so the site is crawled once | `discover_candidates(session)`, `match_candidate(device, row)` |

Start from an existing profile: `ge_healthcare.py` or `baxter.py` for Tier 1, `grason_stadler.py` for Tier 2.
Then add one import line and one registration line in `profiles/__init__.py`:

```python
from images_documents.profiles.example_medical import PROFILE as _EXAMPLE_MEDICAL_PROFILE
PROFILES[_EXAMPLE_MEDICAL_PROFILE.name] = _EXAMPLE_MEDICAL_PROFILE
```

Doc Search finds the profile through the registry by its `name` (normalized). If the vendor name
users type differs from the profile name, add an alias (section 1).

Rules the existing profiles follow:

- Use only public endpoints the vendor's own website uses. Do not bypass CAPTCHAs or bot protection.
- Prefer permanent reference URLs over short-lived signed download links (see
  `ge_healthcare.py`'s `build_reference_url`).
- Keep each request bounded. Doc Search passes a session with a per-request deadline.

## 5. Pick up WordPress document APIs (automatic)

Many manufacturer sites run on WordPress, whose public media API can be searched without a key.
After adding domains to `data/oem_websites.csv`, run:

```sh
.venv/bin/python scripts/scan_wordpress_apis.py            # new domains only
.venv/bin/python scripts/scan_wordpress_apis.py --rescan   # check every site again
```

Hits go to `data/wordpress_apis.csv`, and `docsearch/wordpress_source.py` searches them
automatically. The 2026-12-02 scan checked 8,676 domains and found 2,600.

Vendor-specific sources that fit none of these shapes get their own module, such as
`docsearch/canon_source.py` (Canon product pages and their brochures).

## Test it

```sh
.venv/bin/python docsearch/search.py "Example Medical" "Model 123"   # check report + documents
make test
```

Add an offline test in `tests/` for any new matching or ranking behaviour.
