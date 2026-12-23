"""Build the private trend feed from one snapshot of the credited game ledger."""
from collections import defaultdict
import gzip
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

if __package__:
    from .refresh_prospect_games import comparison_rows, ROOT
else:
    from refresh_prospect_games import comparison_rows, ROOT

ROOKIE = {"DSL", "FCL", "ACL"}


def payload(directory, season, roster):
    # Roster membership controls the display only. The ledger keeps former
    # players and non-board levels even when no current page can display them.
    index = {p["key"]: dict(p) for p in roster}
    if len(index) != len(roster):
        raise ValueError("Duplicate comparison key")
    games = defaultdict(list)
    flags = defaultdict(list)
    counts = defaultdict(list)
    for (pid, role, level), rows, notes, detail in comparison_rows(directory, season, include_context=True):
        base = str(pid) + role
        key = base + ("R" if level in ROOKIE else "S")
        if key not in index and level in ROOKIE:
            scout = index.get(base + "S")
            if scout and not scout["rank"] and set(scout["levels"]) <= ROOKIE:
                key = base + "S"
        if key not in index:
            continue
        games[key].extend(rows)
        flags[key].extend(notes)
        if detail:
            counts[key].append(level + " · " + detail)
    for key, p in index.items():
        rows = games[key]
        rows.sort(key=lambda g: (g["day"], g["id"]))
        if len({g["id"] for g in rows}) != len(rows):
            raise ValueError("Duplicate game in comparison")
        for g in rows:
            g.pop("team", None)
        p.update(n=len(rows), levels=list(dict.fromkeys(g["level"] for g in rows)),
                 counts=sorted(counts[key]), flags=sorted(flags[key]) +
                 [f for f in p.get("flags", []) if "before release" in f])
        if rows:
            p.pop("absence", None)
    return dict(index=list(index.values()), games=games)


def export_comparison(directory, season, roster_path, as_of):
    directory = Path(directory).resolve()
    if directory.is_relative_to(ROOT.resolve()):
        raise ValueError("Private exports must be outside the checkout")
    data = payload(directory, season, json.loads(roster_path.read_bytes()))
    data.update(season=season, as_of=as_of.isoformat())
    raw = json.dumps(data, separators=(",", ":")).encode()
    temp = NamedTemporaryFile(dir=directory, delete=False)
    try:
        with temp:
            temp.write(gzip.compress(raw, compresslevel=4, mtime=0))
        os.replace(temp.name, directory / f"comparison-{season}.json.gz")
    finally:
        Path(temp.name).unlink(missing_ok=True)
