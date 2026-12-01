"""Resolve a typed manufacturer name to every repo source that can search it.

Doc Search needs to reach all ~650 vendor profiles registered in
``images_documents.oem_api_profile.PROFILES`` (hand-written Tier 1 JSON-API
profiles, Tier 2 sitemap-crawl profiles from ``tier2_batch_profiles`` and
``tier2_gap_fill_profiles``, and the WordPress REST batch), plus the OEM
website catalogue CSV for OEMs that have no profile at all. This module owns
that lookup so ``search`` does not carry its own alias tables.

Public API:
    resolve(manufacturer) -> Resolution
"""
import csv
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from matching import ROOT


WEBSITES_CSV = ROOT / "data" / "oem_websites.csv"

# Corporate suffixes that never distinguish one OEM from another.
_SUFFIXES = {"inc", "llc", "corp", "corporation", "ltd", "limited", "gmbh", "ag", "co",
             "company", "sa", "bv", "plc", "srl", "spa", "kk", "oy", "ab", "as", "nv"}

# Brand aliases a user may type that differ from the registered profile/OEM name.
_ALIASES = {
    "ge": "gehealthcare", "generalelectric": "gehealthcare", "gemedicalsystems": "gehealthcare",
    "geultrasound": "gehealthcare", "geultrasoundkorea": "gehealthcare",
    "gehealthcaretechnologies": "gehealthcare", "gehc": "gehealthcare",
    "siemenshealthineers": "siemens", "siemensmedical": "siemens",
    "siemensmedicalsolutions": "siemens", "siemenshealthcare": "siemens",
    "philipshealthcare": "philips", "koninklijkephilips": "philips",
    "philipsmedical": "philips", "strykercorporation": "stryker",
    "hologicinc": "hologic", "freseniusmedicalcare": "fresenius",
    "smithnephew": "smithnephew", "smithandnephew": "smithnephew",
}


def normalize(value):
    """Lowercase, strip accents/punctuation and corporate suffixes, join words.

    Args:
        value: any manufacturer or profile name.
    Returns:
        A compact comparison key such as ``"gehealthcare"``.
    """
    plain = unicodedata.normalize("NFKD", value or "")
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    words = re.findall(r"[a-z0-9]+", plain.casefold().replace("&", " and "))
    while words and words[-1] in _SUFFIXES:
        words.pop()
    return "".join(words)


@dataclass
class Resolution:
    """Everything the registry knows about one manufacturer query.

    Attributes:
        key: normalized manufacturer key (after alias mapping).
        profiles: matching profile objects, Tier 1 API profiles first.
        domains: confirmed OEM website domains (profile config or CSV).
    """
    key: str
    profiles: list = field(default_factory=list)
    domains: list = field(default_factory=list)


@lru_cache(maxsize=1)
def _index():
    """Build (name_key -> [profile]) and (name_key -> {domain}) maps once.

    Loads the profile registry (side effect: imports every profile module and
    their config tables) and the OEM website CSV. Cached for the process.
    """
    from images_documents.oem_api_profile import PROFILES
    from images_documents.profiles import tier2_batch_profiles, tier2_gap_fill_profiles

    by_name, domains = {}, {}

    def add(key, profile=None, domain=None):
        if not key:
            return
        if profile is not None:
            bucket = by_name.setdefault(key, [])
            if profile not in bucket:
                bucket.append(profile)
        if domain:
            domains.setdefault(key, set()).add(domain.lower().removeprefix("www."))

    for name, profile in PROFILES.items():
        if not name.startswith("tier2_"):
            add(normalize(name), profile)

    rows = [(f"tier2_{r['oem_id']}", r) for r in tier2_batch_profiles.TIER2_BATCH_VENDORS]
    rows += [(f"tier2_gap_{r['oem_id']}", r) for r in tier2_gap_fill_profiles.TIER2_GAP_FILL_VENDORS]
    for name, row in rows:
        profile = PROFILES.get(name)
        add(normalize(row["oem_name"]), profile, row.get("domain"))

    if WEBSITES_CSV.is_file():
        with WEBSITES_CSV.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                domain = (row.get("domain") or "").strip()
                if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", domain.lower()):
                    add(normalize(row.get("oem_name", "")), domain=domain)
    return by_name, domains


def resolve(manufacturer):
    """Find all profiles and website domains for a typed manufacturer.

    Matching: alias table, then exact normalized name plus prefix match in
    either direction (so "Siemens Healthineers" finds ``siemens`` and
    "Midmark" finds ``Midmark Corporation``) when the shorter key is at least
    five characters, to avoid false hits on short names.

    Args:
        manufacturer: text typed by the user; may be empty.
    Returns:
        A ``Resolution`` (empty lists when nothing matches or input is blank).
    """
    key = normalize(manufacturer)
    key = _ALIASES.get(key, key)
    result = Resolution(key=key)
    if not key:
        return result
    by_name, domains = _index()
    names = {n for n in (*by_name, *domains)
             if n == key or (min(len(n), len(key)) >= 5 and (n.startswith(key) or key.startswith(n)))}
    for name in sorted(names):
        for profile in by_name.get(name, ()):
            if profile not in result.profiles:
                result.profiles.append(profile)
        # Prefix-matched names can belong to unrelated companies (Zimmer Group vs
        # Zimmer Biomet), so when the exact name has domains, use only those.
        if key in domains and name != key:
            continue
        for domain in sorted(domains.get(name, ())):
            if domain not in result.domains:
                result.domains.append(domain)
    from images_documents.oem_api_profile import OemApiProfile
    result.profiles.sort(key=lambda p: not isinstance(p, OemApiProfile))
    return result
