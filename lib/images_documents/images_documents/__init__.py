"""Equipment photo/document discovery pipeline for catalog.device_asset_staging.

Phase 1 (this package, current scope): device-level equipment photos and
drawings, discovered via the same Tier A/B shape as cost/ (Shopify
federation, then paced web search), since a photo is device-specific the
same way a price is -- not OEM-wide like address/'s contact info.

Phase 2 (not built yet): the other 11 document categories (User Manual,
IFU, Wiring Diagram, ...), OEM-level, crawling an OEM's own site for
downloads/manuals/spec-sheet pages the way address/ crawls for a contact
page. See ../README.md.

Security note (applies to every phase so far): no file body is ever
downloaded. Discovery/classification work only on HTML and the URL string
itself; any metadata check uses HTTP HEAD, never GET. This is what lets
this tool honestly sidestep PRODUCTION_PLAN.md section 6.2's
file-scanning/sandboxing requirement rather than ignore it -- there is no
downloaded file for ClamAV to scan because none is ever downloaded.
"""
