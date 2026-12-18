"""Prepare separate private display files outside Git, independent of any preview."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from web.career_outlook import APPROVED_EDITION, digest  # noqa: E402


def package(edition, workloads, directory, callups=None):
    sys.path.insert(0, str(ROOT / "src"))
    from web.club_projections import APPROVED_CALLUPS, APPROVED_WORKLOADS
    directory = directory.resolve()
    if directory.is_relative_to(ROOT):
        raise ValueError("Choose storage outside the checkout")
    forecast = json.loads(edition.read_bytes())
    checksum = forecast.pop("sha256")
    if digest(forecast) != checksum or checksum != APPROVED_EDITION:
        raise ValueError("Wrong edition")
    forecast["sha256"] = checksum
    lines = {}
    for key, row in json.loads(workloads.read_bytes()).items():
        lines[key] = {k: row[k] for k in ("stats", "id", "old", "reason", "role_split") if k in row}
        lines[key]["work"] = {"role": row["work"]["role"]}
    if digest(lines) != APPROVED_WORKLOADS:
        raise ValueError("Wrong conditional estimates")
    scenarios = None
    if callups is not None:
        scenarios = json.loads(callups.read_bytes())
        if digest(scenarios) != APPROVED_CALLUPS:
            raise ValueError("Wrong call-up scenarios")
    directory.mkdir(parents=True, exist_ok=True)
    if scenarios is not None:
        _write(directory / "hp-callups-2027.json", scenarios)
    _write(directory / "hp-workloads-2027.json", lines)
    return _write(directory / "career-outlook-2027.json", {"edition": forecast})


def _write(target, payload):
    directory = target.parent
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
        tmp = Path(f.name)
    try:
        with tmp.open("w", encoding="utf8") as output:
            json.dump(payload, output,
                      ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("edition", "workloads", "directory"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--callups", type=Path, help="Approved display-only call-up scenarios")
    print(package(**vars(parser.parse_args())))
