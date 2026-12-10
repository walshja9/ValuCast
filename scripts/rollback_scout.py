"""Restore live legacy Scout data, optionally reversing one pinned branding commit in the same PR."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

import requests


ROOT = Path(__file__).resolve().parents[1]
REPO = "walshja9/ValuCast"
SELECTOR = "config/scout_release.json"
PRESENTATION_DIRS = ("static/", "templates/", "web/scout_rehearsal_assets/", "web/scout_rehearsal_templates/")
WRITERS = {
    "daily-public-data.yml", "roster-pulse.yml", "prospect-shadow.yml",
    "aaa-statcast-bootstrap.yml", "plate-discipline-bootstrap.yml", "deploy.yml",
}


def git(*args, raw=None, env=None):
    return subprocess.run(
        ["git", "-C", str(ROOT), *args], input=raw, stdout=subprocess.PIPE,
        check=True, env=env,
    ).stdout


def ref(branch):
    rows = git("ls-remote", "--refs", "origin", f"refs/heads/{branch}").splitlines()
    if len(rows) > 1:
        raise ValueError("Ambiguous remote branch")
    if not rows:
        return None
    sha = rows[0].split()[0].decode("ascii")
    git("fetch", "--no-write-fetch-head", "--no-tags", "origin", sha)
    return sha


class Service:
    def __init__(self):
        origins = {git("remote", "get-url", *mode, "--all", "origin").decode().strip()
                   for mode in ([], ["--push"])}
        if origins in ({"https://github.com/walshja9/ValuCast.git"},
                       {"git@github.com:walshja9/ValuCast.git"}):
            self.api = f"https://api.github.com/repos/{REPO}"
            self.site = "https://valucast.app"
            token = subprocess.check_output(["gh", "auth", "token", "--hostname", "github.com"],
                                            text=True).strip()
            self.headers = {"Authorization": f"Bearer {token}"}
            self.interval = 15
        else:
            if len(origins) != 1 or not Path(next(iter(origins))).is_dir():
                raise ValueError("Unrecognized origin; refusing to publish")
            endpoint = git("config", "--local", "--get", "scout.rehearsalEndpoint").decode().strip()
            url = urlparse(endpoint)
            if url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password:
                raise ValueError("A local Git rehearsal requires a loopback-only service")
            self.api = endpoint + "/repos/" + REPO
            self.site = endpoint
            self.headers = {}
            self.interval = 0.1

    def github(self, path, method="GET", **kwargs):
        response = requests.request(method, self.api + path, headers=self.headers, timeout=30,
                                    allow_redirects=False, **kwargs)
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("Unexpected API redirect")
        return response.json() if response.content else None

    def quiet(self):
        for status in ("queued", "in_progress", "waiting", "requested", "pending"):
            page = 1
            while True:
                data = self.github("/actions/runs", params={
                    "status": status, "per_page": 100, "page": page,
                })
                runs = data["workflow_runs"]
                for run in runs:
                    if run["path"].split("@")[0].split("/")[-1] in WRITERS:
                        raise ValueError(f"Publish/deploy work is {status}: {run['html_url']}. Rerun after it ends.")
                if len(runs) < 100:
                    break
                page += 1

    def ready(self, sha):
        try:
            result = requests.get(self.site + "/health/ready", timeout=15, allow_redirects=False)
            health = result.json() if result.ok else {}
            return (health.get("ready") is True and health.get("commit") == sha
                    and health.get("scout_active") == "legacy")
        except (ValueError, requests.RequestException):
            return False


def changed_paths(before, after):
    names = git("diff", "--no-renames", "--no-ext-diff", "--name-only", "-z", before, after, "--")
    return {name.decode("utf-8") for name in names.split(b"\0") if name}


def brand_restoration(tip, brand):
    if not re.fullmatch(r"[0-9a-f]{40}", brand):
        raise ValueError("Use the full reviewed 40-character branding commit")
    parents = git("rev-list", "--parents", "-n1", brand).decode().split()
    if len(parents) != 2 or parents[0] != brand or git("merge-base", tip, brand).decode().strip() != brand:
        raise ValueError("Branding pin must be a single-parent commit in master's history")
    parent = parents[1]
    paths = changed_paths(parent, brand)
    # The operator pin identifies the reviewed presentation change. Keep data, deployment,
    # and operational controls outside the files a brand rollback can rewrite.
    for path in paths:
        if path.startswith(PRESENTATION_DIRS) or path in ("app.py", "web/share_pages.py", "web/statcast_store.py"):
            continue
        if path.startswith("tests/") and path != "tests/test_scout_brand_rollback.py":
            continue
        if re.fullmatch(r"scripts/build_(?:og_card|[^/]*(?:brand|social|icon)[^/]*)\.py", path):
            continue
        raise ValueError(f"Unexpected file in branding commit: {path}")
    if not any(p.startswith(PRESENTATION_DIRS) for p in paths):
        raise ValueError("Branding commit contains no presentation assets")
    if not paths.intersection(changed_paths(brand, tip)):
        return parent, paths
    if not paths.intersection(changed_paths(parent, tip)):
        return parent, set()  # All brand files already equal their pre-launch versions.
    raise ValueError("A branding file was edited or partially restored after launch. Inspect before rollback.")


def rollback_tree(tip, brand_commit=None):
    brand_parent, brand_paths = brand_restoration(tip, brand_commit) if brand_commit is not None else (None, set())
    selector = json.loads(git("show", f"{tip}:{SELECTOR}"))
    if selector["active"] not in ("clean", "legacy"):
        raise ValueError("Unrecognized release selector")
    changed = set(brand_paths)
    with tempfile.TemporaryDirectory(prefix="scout-rollback-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"), GIT_LITERAL_PATHSPECS="1")
        git("read-tree", tip, env=env)
        if brand_paths:
            names = b"".join(p.encode("utf-8") + b"\0" for p in sorted(brand_paths))
            git("restore", "--staged", f"--source={brand_parent}", "--pathspec-from-file=-",
                "--pathspec-file-nul", raw=names, env=env)
        if selector["active"] == "clean":
            selector["active"] = "legacy"
            wanted = (json.dumps(selector, indent=2, ensure_ascii=False) + "\n").encode()
            blob = git("hash-object", "-w", "--stdin", raw=wanted).decode().strip()
            git("update-index", "--cacheinfo", f"100644,{blob},{SELECTOR}", env=env)
            changed.add(SELECTOR)
        tree = git("write-tree", env=env).decode().strip()
    if changed_paths(tip, tree) != changed:
        raise ValueError("Rollback would overwrite another file or fail to restore the exact branding assets")
    if brand_paths and brand_paths.intersection(changed_paths(brand_parent, tree)):
        raise ValueError("Rollback did not restore the exact pre-brand files")
    return tree


def rollback_head(tip, tree, brand_commit):
    branch = "ops/scout-rollback-" + tip[:12]
    if brand_commit:
        branch += "-brand-" + brand_commit[:12]
    head = ref(branch)
    if head is None:
        message = "Restore legacy Scout serving"
        if brand_commit:
            message += f" and reverse branding commit {brand_commit}"
        head = git("commit-tree", tree, "-p", tip, "-m", message).decode().strip()
        git("push", "origin", f"{head}:refs/heads/{branch}")
    if (git("rev-list", "--parents", "-n1", head).decode().split() != [head, tip]
            or git("rev-parse", f"{head}^{{tree}}").decode().strip() != tree):
        raise ValueError("Rollback branch has unexpected contents")
    return branch, head


def protected_merge(service, tip, tree, brand_commit):
    branch, head = rollback_head(tip, tree, brand_commit)
    title = "Restore the latest legacy Scout list and prices"
    body = "Operational rollback. This changes only the public Scout selector and preserves daily data and history."
    if brand_commit:
        title += " and the previous brand"
        body = f"Restore legacy Scout serving and reverse the reviewed brand change {brand_commit} on current master."
    opened = service.github("/pulls", params={"state": "open", "head": f"walshja9:{branch}", "base": "master"})
    pr = opened[0] if opened else service.github("/pulls", "POST", json={
        "head": branch, "base": "master", "title": title, "body": body,
    })
    number = pr["number"]
    print(f"Waiting for required checks on {pr['html_url']}", flush=True)
    deadline = time.monotonic() + 90 * 60
    while time.monotonic() < deadline:
        current = service.github(f"/pulls/{number}")
        if current["head"]["sha"] != head or current["base"]["sha"] != tip:
            raise ValueError("The PR or master changed. Rerun against the current master.")
        if current["state"] != "open":
            raise ValueError("Rollback PR is no longer open. Rerun to inspect master.")
        checks = service.github(f"/commits/{head}/check-runs", params={"check_name": "pytest"})["check_runs"]
        if (current["mergeable_state"] == "clean" and current["mergeable"] is True
                and any(c["conclusion"] == "success" for c in checks)):
            break
        if checks and all(c["status"] == "completed" and c["conclusion"] != "success" for c in checks):
            raise ValueError(f"Required pytest failed; see {pr['html_url']}")
        if current["mergeable"] is False:
            raise ValueError("Rollback PR conflicts with current master")
        time.sleep(service.interval)
    else:
        raise ValueError("Required checks have not cleared in 90 minutes. The PR is still available for inspection.")
    service.quiet()
    if ref("master") != tip:
        raise ValueError("Master moved during the checks. Rerun against its new tip.")
    result = service.github(f"/pulls/{number}/merge", "PUT", json={"sha": head, "merge_method": "merge"})
    if result.get("merged") is not True:
        raise ValueError("GitHub did not merge the rollback PR")
    return result["sha"]


def main(brand_commit=None):
    if brand_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", brand_commit):
        raise ValueError("Use the full reviewed 40-character branding commit")
    service = Service()
    tip = ref("master")
    if not tip:
        raise ValueError("No remote master branch")
    tree = rollback_tree(tip, brand_commit)
    if git("rev-parse", f"{tip}^{{tree}}").decode().strip() != tree:
        service.quiet()
        tip = protected_merge(service, tip, tree, brand_commit)
    if ref("master") != tip or git("rev-parse", f"{tip}^{{tree}}").decode().strip() != tree:
        raise ValueError("Master changed before the deployment check. Rerun to inspect the latest selection.")
    if not service.ready(tip):
        service.quiet()
        service.github("/actions/workflows/deploy.yml/dispatches", "POST", json={"ref": "master"})
        print(f"Waiting for valucast.app to serve {tip}", flush=True)
        deadline = time.monotonic() + 20 * 60
        while time.monotonic() < deadline:
            if service.ready(tip):
                break
            time.sleep(service.interval)
        else:
            raise ValueError("The rollback selection is on master. Hosted readiness is still unconfirmed; rerun.")
    print(f"Legacy selection served at {tip}", flush=True)
    if brand_commit:
        print(f"Verified restoration of branding from before {brand_commit}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brand-commit", help="full SHA of the single reviewed brand-only commit")
    try:
        main(parser.parse_args().brand_commit)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, requests.RequestException) as error:
        sys.exit(f"Rollback stopped: {error}")
