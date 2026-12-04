#!/usr/bin/env python3
"""Post-deploy smoke check.

Usage: python scripts/smoke_check.py <base_url> [expected_commit_sha]

Checks the three board links, the retired Trade URL, readiness and (when supplied)
the expected revision. Exits non-zero on any failure.
"""
import json
import sys
import urllib.error
import urllib.request


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "valucast-smoke"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, resp.read().decode("utf-8", "replace")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: smoke_check.py <base_url> [expected_commit_sha]", file=sys.stderr)
        return 2
    base = sys.argv[1].rstrip("/")
    expected = sys.argv[2] if len(sys.argv) > 2 else None
    problems: list[str] = []

    try:
        _, home = _get(base + "/")
        # Horizon tabs are navigation links (not radios) since the UI pass.
        for board in ("dynasty", "prospects", "redraft"):
            if f'href="/{board}"' not in home:
                problems.append(f"{board.title()} link missing from home")
        if "Dynasty data is not available" in home:
            problems.append("home shows DD-unavailable fallback notice")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"GET / failed: {exc}")

    try:
        status, _ = _get(base + "/trade")
        problems.append(f"retired /trade returned HTTP {status}, expected 404")
    except urllib.error.HTTPError as exc:
        if exc.code != 404 or exc.geturl() != base + "/trade":
            problems.append(f"retired /trade resolved to {exc.geturl()} (HTTP {exc.code}), expected a direct 404")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"GET /trade failed: {exc}")

    try:
        status, body = _get(base + "/health/ready")
        data = json.loads(body)
        if status != 200 or not data.get("ready"):
            problems.append(f"/health/ready not ready (status {status}): {data}")
        if expected and data.get("commit"):
            if not data["commit"].startswith(expected[:7]):
                problems.append(
                    f"deployed commit {data['commit']} != expected {expected[:7]}"
                )
    except Exception as exc:  # noqa: BLE001
        problems.append(f"GET /health/ready failed: {exc}")

    if problems:
        print("SMOKE CHECK FAILED:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"Smoke check OK against {base}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
