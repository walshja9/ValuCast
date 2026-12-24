"""Deployment invariants for the single-worker Render service."""

import shlex
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_web_worker_does_not_retire_on_request_count():
    lines = (ROOT / "render.yaml").read_text(encoding="utf-8").splitlines()
    (command,) = (
        line.split(":", 1)[1]
        for line in lines
        if line.strip().startswith("startCommand: gunicorn app:app ")
    )
    args = shlex.split(command)
    for option, value in (("--workers", "1"), ("--threads", "4"), ("--max-requests", "0")):
        assert args.count(option) == 1
        assert args[args.index(option) + 1] == value


def test_blueprint_keeps_the_existing_service_capacity():
    lines = (ROOT / "render.yaml").read_text(encoding="utf-8").splitlines()
    assert not any(line.strip().startswith("plan:") for line in lines)


@pytest.mark.parametrize("name", ["daily-public-data", "roster-pulse"])
def test_refresh_uses_one_deploy_trigger_only_after_push(name):
    workflow = (ROOT / ".github/workflows" / f"{name}.yml").read_text(encoding="utf-8")
    publish, deploy = workflow.split("- name: Trigger Render deploy")
    commit = next(line for line in publish.splitlines() if line.strip().startswith("git commit -m"))
    assert "${RENDER_DEPLOY_HOOK_URL:+ [skip render]}" in commit
    assert "id: publish" in publish
    assert publish.index("git push origin master") < publish.index(
        'echo "pushed=true" >> "$GITHUB_OUTPUT"'
    )
    assert "steps.publish.outputs.pushed == 'true' && env.RENDER_DEPLOY_HOOK_URL != ''" in deploy
    assert "curl -fsS --retry" in deploy
    assert "::error::" in deploy and "exit 1" in deploy


def test_daily_preflight_recognizes_both_refresh_markers():
    daily = (ROOT / ".github/workflows/daily-public-data.yml").read_text(encoding="utf-8")
    assert r'select(. == \"$marker\" or . == \"$marker [skip render]\")' in daily
