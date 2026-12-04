"""The scheduled digest stays silent while all linked features are retired."""
import builtins
import os
import urllib.request
from pathlib import Path

import pytest

from scripts import build_post_drafts


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("A suspended post digest attempted to read or send data")

    # Guard the old artifact and archive entry points, and direct file/network IO.
    for loader in ("_load_model", "_prior_mirror", "_load_scorecard"):
        monkeypatch.setattr(build_post_drafts, loader, unexpected, raising=False)
    monkeypatch.setattr(Path, "open", unexpected)
    monkeypatch.setattr(builtins, "open", unexpected)
    monkeypatch.setattr(urllib.request, "urlopen", unexpected)


@pytest.mark.parametrize("flags", [[], ["--send"]], ids=["print", "scheduled-send"])
def test_retired_post_families_emit_only_a_local_status(monkeypatch, capsys, flags):
    # Present synthetic credentials. Even the scheduled --send form must leave them alone.
    keys = {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"}
    for key in keys:
        monkeypatch.setenv(key, "synthetic-credential")
    original = type(os.environ).__getitem__

    def forbid_credential_read(env, key):
        assert key not in keys, "The suspended digest read a Telegram credential"
        return original(env, key)

    monkeypatch.setattr(type(os.environ), "__getitem__", forbid_credential_read)
    assert build_post_drafts.main(["build_post_drafts.py", *flags]) == 0
    assert capsys.readouterr().out.strip() == (
        "ValuCast post drafts are paused because their supporting public pages have been retired."
    )


@pytest.mark.parametrize("flag", ["--sen", "--sennd"])
def test_unknown_options_fail(flag):
    with pytest.raises(SystemExit) as exc:
        build_post_drafts.main(["build_post_drafts.py", flag])
    assert exc.value.code == 2
