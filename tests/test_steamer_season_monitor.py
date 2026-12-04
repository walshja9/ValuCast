import io
import json
from unittest.mock import Mock, call

import pytest

from scraper import season
from scripts import check_steamer_season as monitor


@pytest.mark.parametrize("context,target", [(2026, 2027), (2027, 2027)])
def test_completed_2027_flip_makes_no_provider_requests(
    monkeypatch, tmp_path, capsys, context, target
):
    monkeypatch.setattr(season, "CONTEXT_SEASON", context)
    monkeypatch.setattr(season, "TARGET_SEASON", target)
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    draft = Mock(side_effect=AssertionError("unexpected draft request"))
    feed = Mock(side_effect=AssertionError("unexpected projection request"))
    monkeypatch.setattr(monitor, "urlopen", draft)
    monkeypatch.setattr(monitor, "fetch_projections", feed)

    monitor.main()

    draft.assert_not_called()
    feed.assert_not_called()
    assert output.read_text().splitlines() == ["verdict=skipped"]
    log = capsys.readouterr().out
    assert "2026" in log and "2027" in log
    assert f"context={context}, target={target}" in log


@pytest.mark.parametrize("n,expected", [(0, "unknown"), (249, "not_live"), (250, "live")])
def test_pending_2027_flip_checks_the_original_class_and_both_roles(
    monkeypatch, tmp_path, n, expected
):
    monkeypatch.setattr(season, "CONTEXT_SEASON", 2026)
    monkeypatch.setattr(season, "TARGET_SEASON", 2026)
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    picks = [{"person": {"id": i}} for i in range(1, 251)]
    draft_body = {"drafts": {"rounds": [{"picks": picks}]}}
    draft = Mock(return_value=io.BytesIO(json.dumps(draft_body).encode()))
    hitters = [{"xMLBAMID": str(i)} for i in range(1, n // 2 + 1)]
    pitchers = [{"MLBAMID": i} for i in range(n // 2 + 1, n + 1)]
    feed = Mock(side_effect=[hitters, pitchers])
    monkeypatch.setattr(monitor, "urlopen", draft)
    monkeypatch.setattr(monitor, "fetch_projections", feed)

    monitor.main()

    draft.assert_called_once_with("https://statsapi.mlb.com/api/v1/draft/2025", timeout=30)
    assert feed.call_args_list == [call("steamer", "bat"), call("steamer", "pit")]
    assert output.read_text().splitlines() == [f"verdict={expected}"]
