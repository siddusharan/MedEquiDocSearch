"""
Shared output-path helper for Stage 1 CLIs (scripts/verify_oem_matches.py
and its Tier 1/Tier 2 vendor profiles). Every profile in profiles/ used to
compute its own `OUT_PATH = str(Path(__file__).resolve().parent.parent.parent
/ "<vendor>_confirmed_matches.json")` -- byte-identical except for the
vendor slug, copy-pasted into 20+ files -- so this module is that already-
duplicated boilerplate, factored out per CLAUDE.md's >3-files-duplicated
rule instead of staying copy-pasted.

Also fixes a file-structure issue: those paths used to land directly in
the package's repo root (images_documents/, alongside pyproject.toml),
mixed in with source and config files. Every Stage 1 output artifact now
lands in RESULTS_DIR (images_documents/results/) instead, so the repo
root only ever holds source, config, and docs -- see PIPELINE_ARCHITECTURE.md
"Where things end up".
"""
from pathlib import Path

# images_documents/results/ -- one level up from this file's package dir,
# i.e. the repo root (parent.parent), not the images_documents/images_documents/
# package dir itself.
REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "results"


def confirmed_matches_path(vendor_slug):
    """
    Path to a vendor's Stage 1 output file, e.g.
    confirmed_matches_path("baxter") -> images_documents/results/baxter_confirmed_matches.json.
    Creates RESULTS_DIR if it doesn't exist yet (mirrors the old
    per-profile behavior of writing straight into an always-present repo
    root -- results/ isn't guaranteed to exist on a fresh checkout).
    Returns a str, not a Path, since every caller (json.dump's open(),
    argparse defaults) historically expected a str here.
    """
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    return str(RESULTS_DIR / f"{vendor_slug}_confirmed_matches.json")
