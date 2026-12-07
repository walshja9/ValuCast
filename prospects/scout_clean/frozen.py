"""Freezing step D's forecasts before any scored career is read.

`run` makes every batch of forecasts in the plan, writes them all with their
settings to one file, reads that file back and checks its full SHA-256, and only
then scores the read-back copy. The file is never overwritten.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from prospects.scout_clean.evaluate import CANDIDATES, SEALED, approved


def write(path, batches) -> str:
    """Write the batches (role, horizon, classes, rows, record) once; return the file's SHA-256."""
    body = json.dumps({"batches": [
        {**batch, "record": [{"candidate": candidate, "class": year, **used}
                             for (candidate, year), used in batch["record"].items()]}
        for batch in batches]}, allow_nan=False, sort_keys=True).encode("utf8")
    with open(path, "xb") as handle:
        handle.write(body)
    return hashlib.sha256(body).hexdigest()


def read(path, sha256: str) -> list:
    """The batches, only if the file's SHA-256 is exactly the one given."""
    body = Path(path).read_bytes()
    found = hashlib.sha256(body).hexdigest()
    if found != sha256:
        raise ValueError(f"{path}: SHA-256 {found}, expected {sha256}: the frozen forecasts are not the ones written")
    batches = json.loads(body)["batches"]
    for batch in batches:
        batch["record"] = {(used.pop("candidate"), used.pop("class")): used for used in batch["record"]}
    return batches


def run(study, plan, path, candidates=CANDIDATES) -> tuple:
    """(SHA-256, batches with scored rows) for a plan of (role, horizon, classes).

    The whole plan is checked before anything is forecast, and nothing is judged for scoring until every
    batch has been written and read back. The sealed 2022 pitchers run alone.
    """
    for role, horizon, classes in plan:
        approved(role, classes, horizon)
    if len(plan) > 1 and any((role, horizon, list(classes)) == (SEALED[0], SEALED[1], [SEALED[2]])
                             for role, horizon, classes in plan):
        raise ValueError("the sealed 2022 pitchers run alone: a plan with them holds that one batch and nothing else")
    made = []
    for role, horizon, classes in plan:
        rows, record = study.forecasts(role, classes, horizon, candidates)
        made.append({"role": role, "horizon": horizon, "classes": list(classes), "rows": rows, "record": record})
    digest = write(path, made)
    batches = read(path, digest)
    for batch in batches:
        batch["rows"] = study.score(batch["rows"], batch["role"], batch["horizon"])
    return digest, batches
