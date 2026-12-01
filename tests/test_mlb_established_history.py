import csv
import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_mlb_established_history.py"


def builder():
    spec = importlib.util.spec_from_file_location("established_history_builder", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_levels(path, rows):
    with path.open("w", encoding="ascii", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def inputs(tmp_path):
    hitting, pitching, coefficients = [tmp_path / name for name in ("hitting.csv", "pitching.csv", "coefficients.json")]
    write_levels(hitting, [
        dict(playerID="1", yearID=2026, level="MLB", plateAppearances=100),
        dict(playerID="1", yearID=2026, level="MLB", plateAppearances=50),
        dict(playerID="1", yearID=2025, level="MLB", plateAppearances=125),
        dict(playerID="1", yearID=2024, level="AAA", plateAppearances=600),
        dict(playerID="1", yearID=2023, level="MLB", plateAppearances=700),
        dict(playerID="1", yearID=2027, level="MLB", plateAppearances=700),
    ])
    write_levels(pitching, [
        dict(playerID="2", yearID=2026, level="MLB", outs=60, gamesPlayed=8, gamesStarted=6),
        dict(playerID="2", yearID=2026, level="MLB", outs=30, gamesPlayed=4, gamesStarted=0),
        dict(playerID="2", yearID=2025, level="MLB", outs=180, gamesPlayed=40, gamesStarted=0),
        dict(playerID="2", yearID=2024, level="MLB", outs=91, gamesPlayed=10, gamesStarted=10),
    ])
    coefficients.write_text(json.dumps({"training_target_seasons": [2016,2017,2018,2019],
        "roles": {role: {"a": 1, "b1": .8, "b2": -.1} for role in ("H", "SP", "RP")}}), encoding="ascii")
    return hitting, pitching, coefficients


def test_refresh_builder_exists():
    assert SCRIPT.is_file(), "The explicit offline history refresh builder is required"


def test_mlb_team_rows_and_three_year_role_history(tmp_path):
    hitting, pitching, coefficients = inputs(tmp_path)
    result = builder().build_history(hitting, pitching, coefficients, 2026)
    assert result["latest_completed_season"] == 2026
    assert result["players"]["1"] == {"H": {"2025": 125, "2026": 150}}
    assert result["players"]["2"]["SP"] == {"2024": 91 / 3, "2026": 30}
    assert result["players"]["2"]["RP"] == {"2025": 60}
    assert result["coefficients"]["RP"] == {"a": 1, "b1": .8, "b2": -.1}
    assert len(result["coefficient_sha256"]) == 64
    assert result == builder().build_history(hitting, pitching, coefficients, 2026)


def test_invalid_workload_is_rejected(tmp_path):
    hitting, pitching, coefficients = inputs(tmp_path)
    write_levels(pitching, [dict(playerID="2", yearID=2026, level="MLB", outs=-1, gamesPlayed=1, gamesStarted=1)])
    with pytest.raises(ValueError, match="outs"):
        builder().build_history(hitting, pitching, coefficients, 2026)


def test_nonfinite_coefficients_are_rejected(tmp_path):
    hitting, pitching, coefficients = inputs(tmp_path)
    frozen = json.loads(coefficients.read_text())
    frozen["roles"]["H"]["a"] = float("nan")
    coefficients.write_text(json.dumps(frozen))
    with pytest.raises(ValueError, match="coefficient"):
        builder().build_history(hitting, pitching, coefficients, 2026)
