"""Exercise the rollback operator with Git objects and an offline deployment double."""
import json
import subprocess

import pytest

from scripts import rollback_scout as operator


FORMATS = ("5x5", "6x6", "7x7", "7x7_ops", "obp", "points", "saves_holds")


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("scout-rollback-git")
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)

    def snapshot(updates, *parents):
        if parents:
            operator.git("read-tree", parents[0])
        else:
            operator.git("read-tree", "--empty")
        for path, contents in updates.items():
            if contents is None:
                operator.git("update-index", "--force-remove", "--", path)
            else:
                blob = operator.git("hash-object", "-w", "--stdin", raw=contents).decode().strip()
                operator.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        tree = operator.git("write-tree").decode().strip()
        actor = "Fixture <fixture@example.invalid> 1780000000 +0000"
        text = (f"tree {tree}\n" + "".join(f"parent {p}\n" for p in parents)
                + f"author {actor}\ncommitter {actor}\n\nfixture\n")
        # Store an unreachable object. No remote or branch is created or updated.
        return operator.git("hash-object", "-t", "commit", "-w", "--stdin", raw=text.encode()).decode().strip()

    with pytest.MonkeyPatch.context() as isolated:
        isolated.setattr(operator, "ROOT", tmp_path)
        yield snapshot


@pytest.fixture(scope="module")
def release(repo):
    overnight = {f"data/{fmt}.csv": f"{fmt},overnight\n".encode() for fmt in FORMATS}
    old = repo({**overnight, operator.SELECTOR: b'{"active":"legacy","period":2026}\n',
                "app.py": b"older renderer", "static/old.svg": b"older mark"})
    brand = repo({"app.py": b"new renderer", "static/old.svg": None,
                  "static/new mark.png": b"\x89PNG\r\n", "static/wordmark.svg": b"wordmark"}, old)
    clean = repo({operator.SELECTOR: b'{"active":"clean","period":2026}\n'}, brand)
    refresh = {f"data/{fmt}.csv": f"{fmt},morning refresh\n".encode() for fmt in FORMATS}
    latest = repo({**refresh, "templates/other.html": b"later feature"}, clean)
    return old, brand, latest


def test_joint_and_selector_only_restore_exact_separate_trees(repo, release):
    old, brand, latest = release
    tree = operator.rollback_tree(latest, brand)
    refreshed_paths = {f"data/{fmt}.csv" for fmt in FORMATS}
    assert operator.changed_paths(old, tree) == {operator.SELECTOR, "templates/other.html"} | refreshed_paths
    for fmt in FORMATS:
        assert operator.git("show", f"{tree}:data/{fmt}.csv") == f"{fmt},morning refresh\n".encode()
    assert json.loads(operator.git("show", f"{tree}:{operator.SELECTOR}")) == {"active": "legacy", "period": 2026}
    # The established default retains all post-launch design assets.
    assert operator.changed_paths(latest, operator.rollback_tree(latest)) == {operator.SELECTOR}
    # A retry at the original tip is deterministic. A completed rollback needs no additional PR.
    assert operator.rollback_tree(latest, brand) == tree
    done = repo({"app.py": b"older renderer", "static/new mark.png": None,
                 "static/wordmark.svg": None, "static/old.svg": b"older mark",
                 operator.SELECTOR: operator.git("show", f"{tree}:{operator.SELECTOR}")}, latest)
    assert operator.rollback_tree(done, brand) == tree
    # A previous selector-only rollback can still recover the whole brand.
    legacy = repo({operator.SELECTOR: operator.git("show", f"{tree}:{operator.SELECTOR}")}, latest)
    assert operator.rollback_tree(legacy, brand) == tree


@pytest.mark.parametrize("change", [
    {"app.py": b"later renderer fix"},
    {"static/old.svg": b"older mark"},  # someone restored just one file
    {"static/new mark.png": None},
    {"static/old.svg/later": b"new data where the restored asset would go"},
])
def test_conflict_and_partial_restore_stop(repo, release, change):
    _, brand, latest = release
    tip = repo(change, latest)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        operator.rollback_tree(tip, brand)


def test_scout_card_and_list_theme_paths_can_be_the_whole_brand_pin(repo, release):
    old, _, _ = release
    brand = repo({"web/scout_rehearsal_assets/scout.css": b"new theme",
                  "web/statcast_store.py": b"new percentile palette",
                  "web/scout_rehearsal_templates/player_card.html": b"new card"}, old)
    assert operator.rollback_tree(brand, brand) == operator.git("rev-parse", f"{old}^{{tree}}").decode().strip()


def test_joint_rollback_restores_share_page_without_touching_a_later_refresh(repo, release):
    old, _, _ = release
    public = repo({"web/share_pages.py": b"previous share page"}, old)
    brand = repo({"web/share_pages.py": b"new share-page theme", "static/new.svg": b"new mark"}, public)
    activated = repo({operator.SELECTOR: b'{"active":"clean"}\n'}, brand)
    latest = repo({"data/live.csv": b"fresh prices"}, activated)
    restored = operator.rollback_tree(latest, brand)
    assert operator.git("show", f"{restored}:web/share_pages.py") == b"previous share page"
    assert b"static/new.svg" not in operator.git("ls-tree", "-r", "--name-only", restored).splitlines()
    assert operator.git("show", f"{restored}:data/live.csv") == b"fresh prices"
    assert json.loads(operator.git("show", f"{restored}:{operator.SELECTOR}"))["active"] == "legacy"


@pytest.mark.parametrize("path", ["data/live.csv", "config/scout_release.json", "web/scout.py",
                                  ".github/workflows/deploy.yml", "scripts/rollback_scout.py"])
def test_brand_pin_cannot_touch_control_or_data(repo, release, path):
    old, _, _ = release
    bad = repo({path: b"changed", "static/mark.png": b"brand"}, old)
    with pytest.raises(ValueError):
        operator.rollback_tree(bad, bad)


def test_wrong_pin_rejected(repo, release):
    old, brand, latest = release
    sibling = repo({"static/sibling.png": b"sibling"}, old)
    merge = repo({"static/merged.png": b"merge"}, latest, sibling)
    for pin in ("HEAD", brand[:8], sibling, old, merge):
        with pytest.raises(ValueError):
            operator.rollback_tree(merge if pin == merge else latest, pin)


def test_operator_recovers_both_through_one_checked_pr_then_retries_without_changes(
        monkeypatch, repo, release):
    _, pin, latest = release
    target_tree = operator.rollback_tree(latest, pin)
    restored = {
        "app.py": b"older renderer", "static/new mark.png": None, "static/old.svg": b"older mark",
        "static/wordmark.svg": None, operator.SELECTOR: operator.git("show", f"{target_tree}:{operator.SELECTOR}"),
    }
    head = repo(restored, latest)
    merged = repo(restored, latest, head)
    branch = f"ops/scout-rollback-{latest[:12]}-brand-{pin[:12]}"
    refs = {"master": latest, branch: head}
    calls = []

    class Service:
        interval = 0
        live = latest

        def quiet(self):
            calls.append("quiet")

        def github(self, path, method="GET", **kwargs):
            if path == "/pulls" and method == "GET":
                assert kwargs["params"]["head"].endswith(":" + branch)
                return []
            if path == "/pulls" and method == "POST":
                assert pin in kwargs["json"]["body"] and kwargs["json"]["base"] == "master"
                calls.append("open")
                return {"number": 1, "html_url": "offline"}
            if path == "/pulls/1":
                return {"head": {"sha": head}, "base": {"sha": latest}, "state": "open",
                        "mergeable_state": "clean", "mergeable": True}
            if path == f"/commits/{head}/check-runs":
                assert kwargs["params"] == {"check_name": "pytest"}
                calls.append("check rollback head")
                return {"check_runs": [{"status": "completed", "conclusion": "success"}]}
            if path == "/pulls/1/merge" and method == "PUT":
                assert kwargs["json"] == {"sha": head, "merge_method": "merge"}
                refs["master"] = merged
                calls.append("merge")
                return {"merged": True, "sha": merged}
            if path == "/actions/workflows/deploy.yml/dispatches" and method == "POST":
                assert kwargs["json"] == {"ref": "master"}
                self.live = refs["master"]
                calls.append("deploy")
                return None
            pytest.fail(f"unexpected {method} {path}")

        def ready(self, sha):
            return sha == self.live

    service = Service()
    monkeypatch.setattr(operator, "Service", lambda: service)
    monkeypatch.setattr(operator, "ref", refs.__getitem__)
    operator.main(pin)
    assert calls == ["quiet", "open", "check rollback head", "quiet", "merge", "quiet", "deploy"]
    operator.main(pin)
    assert calls.count("merge") == calls.count("deploy") == 1


def test_planted_existing_branch_rejected(monkeypatch, repo, release):
    _, pin, latest = release
    tree = operator.rollback_tree(latest, pin)
    planted = repo({"app.py": b"damaged"}, latest)
    monkeypatch.setattr(operator, "ref", lambda branch: planted)
    with pytest.raises(ValueError, match="unexpected contents"):
        operator.rollback_head(latest, tree, pin)
