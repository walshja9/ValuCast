from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
GLOSSARY = ROOT / "data" / "manual" / "valucast_glossary.json"


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    assert path.exists(), f"{path} is missing"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _registry(**term_overrides):
    term = {
        "id": "sample-rate",
        "term": "Sample Rate",
        "definition": "A test definition.",
        "origin": "original to ValuCast",
        "see_also": [],
    }
    term.update(term_overrides)
    return {
        "schema_version": "1.0",
        "generated_at": "2026-07-26",
        "principle": "Missing data stays missing; estimates are labeled.",
        "changelog": [],
        "terms": [term],
    }


def test_committed_glossary_passes_schema_and_label_coverage():
    schema = _load_script("validate_glossary")
    coverage = _load_script("validate_label_glossary_coverage")

    assert schema.validate(GLOSSARY) == []
    assert coverage.unresolved_labels(GLOSSARY) == []


def test_schema_validator_rejects_malformed_or_untraceable_terms(tmp_path):
    schema = _load_script("validate_glossary")
    cases = [
        (_registry(id=None), "id"),
        (_registry(see_also=["missing-term"]), "see_also"),
        (
            _registry(
                example={
                    "text": "Untraceable.",
                    "source": "data/models/does-not-exist.json",
                }
            ),
            "as_of",
        ),
        (_registry(definition="FanGraphs #12"), "third-party rank"),
    ]

    for index, (payload, expected) in enumerate(cases):
        path = tmp_path / f"case-{index}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert any(expected in problem for problem in schema.validate(path))


def test_schema_validator_enforces_registry_contract(tmp_path):
    schema = _load_script("validate_glossary")
    payload = _registry()
    payload.pop("schema_version")
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    problems = schema.validate(path)
    assert any("schema_version" in problem for problem in problems)
    assert any("20-40 terms" in problem for problem in problems)


def test_coverage_gate_fails_hard_and_honors_visible_exemptions(tmp_path):
    coverage = _load_script("validate_label_glossary_coverage")
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(_registry()), encoding="utf-8")

    assert coverage.unresolved_labels(path, labels={"Mystery Metric"}) == [
        "Mystery Metric"
    ]
    assert coverage.unresolved_labels(path, labels={"Player"}) == []
    assert "warn" not in coverage.main.__code__.co_varnames


def test_retired_glossary_bookmarks_return_404():
    import app as app_module

    client = app_module.app.test_client()
    for url in ("/methodology/glossary", "/glossary"):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 404
        assert "Location" not in response.headers


def test_methodology_and_player_help_links_resolve(monkeypatch):
    import app as app_module
    from web.dynasty_models import DynastyRankingRow

    client = app_module.app.test_client()
    load_artifact = app_module._load_artifact
    changelog = {"changelog": [{"date": "2026-07-10", "title": "Example methodology revision",
                                "detail": "Editorial note for this fixture."}]}
    monkeypatch.setattr(
        app_module, "_load_artifact",
        lambda path: changelog if path == app_module.GLOSSARY_PATH else load_artifact(path),
    )
    methodology = client.get("/methodology").data.decode()
    assert "methodology-principle" in methodology
    assert "Jul 10, 2026" in methodology and "Example methodology revision" in methodology
    assert "max_tokens" not in methodology
    assert 'href="/glossary' not in methodology
    assert 'href="/methodology/glossary' not in methodology

    prospect = DynastyRankingRow(
        id="glossary-example", name="Example Prospect", player_type="prospect",
        positions=("SS",), team="TST", age=20, dynasty_rank=12, dynasty_value=51.0,
        status="minors", mlbam_id="900010", prospect_rank=5, level="AA",
    )
    monkeypatch.setattr(app_module, "dd_store", SimpleNamespace(
        is_available=True, generated_at="glossary-fixture", schema_version="1.1",
        get_all=lambda: [prospect], filter=lambda **_: [prospect],
    ))
    monkeypatch.setattr(
        app_module, "_build_dynasty_player_detail_context",
        lambda player_id, args, *, prospect_score_mode: (
            {"row": prospect, "active_preset": None, "headline_value": prospect.dynasty_value,
             "prospect_score_mode": True} if player_id == prospect.id and prospect_score_mode else None
        ),
    )
    response = client.get(
        f"/player/{prospect.id}?mode=prospects",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    player = response.get_data(as_text=True)
    assert 'href="/glossary' not in player
    anchors = set(re.findall(r'href="/methodology#([a-z0-9-]+)"', player))
    assert {"dynasty-value", "skill", "opportunity", "vc-scout-rank"} <= anchors
    for anchor in anchors:
        assert methodology.count(f'id="{anchor}"') == 1, anchor


def test_glossary_validators_are_daily_build_gates():
    from scripts import run_daily_public_build

    commands = {" ".join(step) for step in run_daily_public_build.VALIDATE_STEPS}
    assert "scripts/validate_glossary.py" in commands
    assert "scripts/validate_label_glossary_coverage.py" in commands
