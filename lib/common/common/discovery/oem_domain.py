"""
OEM domain discovery/validation, shared by every tool that needs to find
"the OEM's own site" for a given oem_id: address/ (Tier 0/1/2, contact
crawl target) and images_documents/ Phase 2 (Tier 0/1/2, document crawl
target). Per SCALING_PLAN.md's tiered architecture:

Tier 0 -- domain hint, no network call:
  Prefer `oem_details.website` when present (28.7% of OEMs, post
  `backfill_oem_websites.py`). Otherwise derive a domain from
  `contact_company_email` (41% of OEMs) -- e.g.
  `info@atosmedical.com` -> `atosmedical.com`. Free consumer email
  providers (gmail.com, yahoo.com, ...) are excluded: they're not the
  OEM's own site.

Tier 2 -- discovery search, one query per OEM (find_domain_via_search):
  For the ~57% of OEMs with no derivable hint, spend a single paced
  Startpage query (the bare OEM name -- see find_domain_via_search's
  docstring for why no query suffix is added) and accept a result
  domain only if it plausibly *is* that OEM: business-directory hosts are
  rejected outright, and the domain must share a significant name token
  with the OEM (or fuzzy-match it strongly). Wrong-site is the dangerous
  failure mode here -- a confidently-extracted result from the wrong
  company is worse than nothing -- so callers cap any Tier-2-sourced
  result at medium confidence.

The actual page-crawl logic (Tier 1, e.g. address.discovery.oem_sites.
gather_oem_contact) is domain-specific -- different target pages, different
stopping condition -- and lives in each tool, not here.
"""
import re
from urllib.parse import urlparse

from rapidfuzz import fuzz

# Consumer/webmail providers -- never a company's own site, so never a
# useful crawl target even though the address is real.
FREE_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com",
    "icloud.com", "live.com", "msn.com", "protonmail.com", "mail.com",
    "yahoo.co.uk", "googlemail.com",
}

# Business directories / data brokers / marketplaces that rank for
# "<company> official website" searches but are not the company. Accepting
# one of these in Tier 2 would scrape a *directory's* content and
# attribute it to the OEM.
DIRECTORY_HOSTS = (
    "dnb.com", "zoominfo.com", "bloomberg.com", "crunchbase.com", "yelp.com",
    "bbb.org", "manta.com", "buzzfile.com", "opencorporates.com", "mapquest.com",
    "yellowpages.com", "importgenius.com", "importyeti.com", "volza.com",
    "medicaldevices.org", "indeed.com", "glassdoor.com", "amazon.", "ebay.",
    "alibaba.com", "made-in-china.com", "thomasnet.com", "kompass.com",
    "europages.", "trustpilot.com", "medline.com", "chamberofcommerce.com",
)

# Corporate suffixes that carry no identity signal when matching an OEM
# name against a domain.
_CORP_NOISE = {
    "inc", "llc", "ltd", "co", "corp", "corporation", "company", "gmbh",
    "ag", "ab", "as", "sa", "srl", "bv", "oy", "kk", "plc", "limited",
    "usa", "us", "america", "medical", "the", "and", "of", "group",
    "holdings", "international", "intl",
}


def domain_hint(website, contact_company_email):
    """Tier 0: best-effort bare domain for an OEM's own site, or None.

    `website` is meant to be a URL, but the stored column occasionally holds
    a bare or `mailto:`-prefixed email instead (confirmed live: oem_id
    11718 "GE Healthcare Technologies" has `website` = "contact@gehealthcare.com",
    which otherwise silently orphaned it from oem_id 7112's real
    `gehealthcare.com` domain family). `urlparse().netloc` includes any
    `user@` userinfo verbatim, so that case is stripped explicitly. If
    what's left isn't even host-shaped (no dot -- e.g. the whole value was
    junk with no real domain to extract), return None rather than a
    malformed value: a bad "domain" would incorrectly union unrelated OEMs
    under it, which is worse than reporting no hint at all.
    """
    if website:
        w = website.strip()
        if w.lower().startswith("mailto:"):
            w = w[len("mailto:"):]
        host = urlparse(w if "://" in w else f"//{w}").netloc.lower()
        host = host.rsplit("@", 1)[-1]  # drop userinfo (e.g. "contact@")
        host = host.split(":")[0]  # drop a port if present
        host = host.removeprefix("www.")
        if host and "." in host:
            return host

    if contact_company_email and "@" in contact_company_email:
        domain = contact_company_email.split("@", 1)[1].strip().lower()
        if domain and domain not in FREE_EMAIL_DOMAINS:
            return domain
    return None


def _name_tokens(oem_name):
    """Significant identity tokens of an OEM name (corp noise stripped)."""
    tokens = re.findall(r"[a-z0-9]{3,}", (oem_name or "").lower())
    return [t for t in tokens if t not in _CORP_NOISE]


def domain_matches_oem(oem_name, domain):
    """
    Does `domain` plausibly belong to `oem_name`? Deliberately conservative
    -- a significant OEM name token appears in the domain, OR the domain
    base fuzzy-matches the collapsed OEM name at >= 85. No tokens (an
    all-corp-noise name like "Medical Co") never validates, since there's
    nothing to check against.

    This gates *every* domain a tool is about to crawl, not just Tier 2
    search results: `oem_details.website` is stored, curated data, but it
    isn't infallible -- a real case caught live had oem_id 9729 "DIO
    Corporation"'s `website` column pointing at gerdentusa.com (a
    different OEM's site entirely, oem_id 7879 "Berman Instruments").
    Trusting a stored column without validation produced a
    confidently-wrong result. Missing is better than wrong.
    """
    if not domain:
        return False
    tokens = _name_tokens(oem_name)
    if not tokens:
        return False
    collapsed = "".join(tokens)
    host = domain.lower().removeprefix("www.")
    base = host.split(".")[0]
    if any(t in host.replace("-", "") for t in tokens):
        return True
    return fuzz.partial_ratio(base, collapsed) >= 85 and len(base) >= 5


def pick_domain_from_results(oem_name, results):
    """
    Tier 2: given [(title, url)] search results, return the first domain
    that plausibly belongs to this OEM (via domain_matches_oem), or None.
    Directory/marketplace hosts are rejected outright regardless of name
    match, since even a name-token hit there is a listing, not the OEM's
    own site. Pure function (no network) so it's unit-testable.
    """
    for _title, url in results:
        host = urlparse(url).netloc.lower().removeprefix("www.")
        if not host or any(d in host for d in DIRECTORY_HOSTS):
            continue
        if domain_matches_oem(oem_name, host):
            return host
    return None


def find_domain_via_search(oem_name):
    """
    Tier 2: one paced whole-web query to find an OEM's own site. Reuses
    discovery.web's throttled Startpage session (2.5s global spacing --
    normal politeness, not evasion; see PRODUCTION_PLAN.md section 4.1).
    Returns a domain or None. Imported lazily so callers that never need
    Tier 2 don't touch the web-search module at all.

    The query is the bare OEM name -- deliberately, not
    f"{oem_name} official website". That suffix was tested live and found
    to return **zero** search results for real, findable companies
    (Hood Laboratories, Cynosure, Nova Biomedical all verified: 0 results
    with the suffix, 6 results and the correct domain without it). It
    wasn't a one-off either -- across every Tier 2 attempt in the dataset
    before this fix, the success rate was 0%. Don't reintroduce a query
    suffix like this without re-testing against real OEM names first.
    """
    from .web import search_web
    return pick_domain_from_results(oem_name, search_web(oem_name, max_results=6))
