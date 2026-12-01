"""
Tier B discovery: price extraction from whole-web search results.

The search itself (search_web, paced Startpage) is shared and lives in
common.discovery.web -- this module only adds the price-specific step of
fetching each result and extracting a price via cost.extraction.price.
find_priced_candidates(query) -> [candidate dicts] with a price attached,
shaped like common.discovery.distributors output so the pipeline can treat
both tiers uniformly.
"""
from urllib.parse import urlparse

from common.discovery.web import _session, search_web

from ..extraction.price import extract_price

MAX_FETCH_PER_QUERY = 2  # how many result URLs to try price-extracting (lean, for batch throughput)


def find_priced_candidates(query, max_fetch=MAX_FETCH_PER_QUERY):
    """
    Search the web, then price-extract the top results. Returns candidates
    shaped like discovery.distributors: {title, price, url, vendor, sku, domain}.
    Only results with a successfully extracted price are returned.
    """
    candidates = []
    for title, url in search_web(query):
        if len(candidates) >= max_fetch:
            break
        price, method = extract_price(url, session=_session)
        if price is None:
            continue
        candidates.append({
            "title": title,
            "price": price,
            "url": url,
            "vendor": "",
            "sku": "",
            "domain": urlparse(url).netloc.lower(),
        })
    return candidates


if __name__ == "__main__":
    import time
    for q in ["Lantz Stat-A-Dyne Wrist price", "Pedicraft Stay Safe Bed 34810 price"]:
        t0 = time.time()
        cands = find_priced_candidates(q)
        print(f"\n'{q}' -> {len(cands)} priced candidates in {time.time()-t0:.1f}s")
        for c in cands:
            print(f"   ${c['price']:>9.2f}  {c['title'][:50]:50s}  [{c['domain']}]")
