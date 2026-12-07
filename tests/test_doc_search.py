"""Offline tests for MedEquiDocSearch: registry resolution, matching, stage runner, ranking.

No network: stages are replaced with stubs. Run from the repo root:
    python -m pytest -q
"""
import time

import search as live
import registry
from matching import exact_phrase


def test_normalize_strips_suffixes_and_punctuation():
    assert registry.normalize("GE HealthCare, Inc.") == "gehealthcare"
    assert registry.normalize("Smith & Nephew") == "smithandnephew"
    assert registry.normalize("") == ""


def test_resolve_aliases_reach_registered_profiles():
    for typed in ("GE", "GE Ultrasound Korea Ltd.", "General Electric"):
        names = [p.name for p in registry.resolve(typed).profiles]
        assert "ge_healthcare" in names, typed
    assert "siemens" in [p.name for p in registry.resolve("Siemens Healthineers").profiles]


def test_resolve_prefix_match_and_exact_domains():
    zimmer = registry.resolve("Zimmer Biomet")
    assert "zimmer" in [p.name for p in zimmer.profiles]
    assert zimmer.domains == ["zimmerbiomet.com"]  # not the unrelated Zimmer Group


def test_resolve_tier2_config_profiles_and_unknown():
    assert registry.resolve("Surgical Specialties").profiles  # tier2 sitemap batch row
    assert registry.resolve("Acme Nonexistent Devices").profiles == []
    assert registry.resolve("").profiles == []


def test_api_profiles_sorted_first():
    from images_documents.oem_api_profile import OemApiProfile
    profiles = registry.resolve("Siemens").profiles
    kinds = [isinstance(p, OemApiProfile) for p in profiles]
    assert kinds == sorted(kinds, reverse=True)


def test_family_pattern_drops_trailing_variant():
    family, pattern = live.family_pattern("Voluson S10 T22")
    assert family == "Voluson S10"
    assert pattern.search("Voluson S10 BT18/BT22 General service Manual")
    assert live.family_pattern("WS-960P") == (None, None)  # "WS" is too short to be a family


def test_normalize_query_handles_by_and_brand_prefix():
    assert live.normalize_query("", "Azurion by Philips") == ("Philips", "Azurion")
    assert live.normalize_query("GE", "GE Revolution CT") == ("GE", "Revolution CT")


def test_run_stages_collects_results_errors_and_timeouts():
    def ok():
        return [{"url": "https://a.example/x.pdf", "title": "x"}]

    def boom():
        raise ValueError("vendor down")

    def slow():
        time.sleep(2)
        return []

    docs, report = live.run_stages([("ok", ok), ("boom", boom), ("slow", slow)],
                                   time.monotonic() + 0.5)
    status = {r["stage"]: r["status"] for r in report}
    assert status == {"ok": "ok", "boom": "error", "slow": "timeout"}
    assert docs[0]["source"] == "ok"


def test_run_stages_returns_early_when_enough_found():
    def many():
        return [{"url": f"https://a.example/{i}.pdf"} for i in range(5)]

    def slow():
        time.sleep(3)
        return []

    t0 = time.monotonic()
    docs, report = live.run_stages([("many", many), ("slow", slow)], t0 + 10,
                                   soft_seconds=0.3, enough=3)
    assert time.monotonic() - t0 < 1.5
    assert len(docs) == 5


def test_search_documents_ranks_and_falls_back_to_family(monkeypatch):
    calls = []

    def fake_build(manufacturer, model, model_match, resolution, relaxed=False):
        calls.append((model, relaxed))
        if not relaxed:
            return [("strict", lambda: [])]
        return [("family", lambda: [
            {"url": "https://ge.example/a", "title": "Voluson S10 BT16 manual",
             "category": "User Manual", "confidence": "manufacturer site"},
            {"url": "https://ge.example/b", "title": "Voluson S10 BT22 service manual",
             "category": "Service Manual", "confidence": "manufacturer site"},
        ])]

    monkeypatch.setattr(live, "build_stages", fake_build)
    monkeypatch.setattr(live, "drop_dead_links", lambda docs, deadline: docs)
    docs, report = live.search_documents("GE", "Voluson S10 T22", with_report=True)
    assert calls == [("Voluson S10 T22", False), ("Voluson S10", True)]
    assert docs[0]["url"] == "https://ge.example/b"  # mentions the T22 variant
    assert all(d["confidence"].startswith("family match") for d in docs)


def test_fda_records_rank_after_documents(monkeypatch):
    monkeypatch.setattr(live, "build_stages", lambda *a, **k: [("s", lambda: [
        {"url": "https://fda.example/k1", "title": "K1", "category": "FDA 510(k) Clearance Record",
         "confidence": "FDA database"},
        {"url": "https://oem.example/m.pdf", "title": "Persona brochure", "category": "PDF document",
         "confidence": "manufacturer site"},
    ])])
    monkeypatch.setattr(live, "drop_dead_links", lambda docs, deadline: docs)
    docs = live.search_documents("Zimmer Biomet", "Persona")
    assert docs[-1]["confidence"] == "FDA database"


def test_exact_phrase_rejects_blank_model():
    import pytest
    with pytest.raises(ValueError):
        exact_phrase("--")
