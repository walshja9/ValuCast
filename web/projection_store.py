from __future__ import annotations

import json
from pathlib import Path

from league_values.models import PlayerPool, PlayerProjection

from .search_fold import fold


class ProjectionStore:
    """Loads and caches player projections from a JSON file."""

    def __init__(self, path: str | Path) -> None:
        self._players: list[PlayerProjection] = []
        self._by_id: dict[str, PlayerProjection] = {}
        self._as_of: str | None = None
        self._ros_status: str | None = None
        self._target_season: int | None = None
        self._projection_phase: str | None = None
        self._load(Path(path))

    def _load(self, path: Path) -> None:
        with path.open("r", encoding="utf-8") as f:
            raw = json.load(f)

        # Load sidecar metadata if present
        meta_path = path.parent / "metadata.json"
        if meta_path.exists():
            with meta_path.open("r", encoding="utf-8") as mf:
                meta_data = json.load(mf)
            self._as_of = meta_data.get("as_of")
            self._ros_status = meta_data.get("ros_status")
            self._target_season = meta_data.get("target_season")
            self._projection_phase = meta_data.get("projection_phase")

        seen_ids: set[str] = set()

        for entry in raw:
            meta = dict(entry.get("metadata", {}))
            meta["team"] = entry.get("team", "")

            stats = dict(entry.get("stats", {}))
            if all(isinstance(stats.get(key), (int, float)) for key in ("1B", "2B", "3B", "HR")):
                stats["TB"] = stats["1B"] + 2 * stats["2B"] + 3 * stats["3B"] + 4 * stats["HR"]
            if all(isinstance(stats.get(key), (int, float)) for key in ("SB", "CS")):
                stats["NSB"] = stats["SB"] - stats["CS"]

            entry_copy = dict(entry)
            entry_copy["metadata"] = meta
            entry_copy["stats"] = stats

            # Deduplicate IDs for two-way players (e.g. Ohtani as hitter + pitcher).
            # Suffix pitcher entry so engine can value each against the correct pool.
            player_id = str(entry_copy.get("id", ""))
            if player_id in seen_ids:
                pool = entry_copy.get("pool", "")
                suffix = "_P" if pool in ("starter", "reliever", "pitcher") else "_H"
                entry_copy["id"] = player_id + suffix
                if "base_id" not in meta:
                    meta["base_id"] = player_id
            seen_ids.add(player_id)

            player = PlayerProjection.from_dict(entry_copy)
            self._players.append(player)
            self._by_id[player.id] = player

    def get_all(self) -> list[PlayerProjection]:
        return list(self._players)

    def get_by_id(self, player_id: str) -> PlayerProjection | None:
        return self._by_id.get(player_id)

    def filter(
        self,
        pool: str | None = None,
        position: str | None = None,
        search: str | None = None,
    ) -> list[PlayerProjection]:
        results = self._players
        if pool:
            pool_enum = PlayerPool(pool)
            if pool_enum is PlayerPool.PITCHER:
                results = [
                    p for p in results
                    if p.pool in (PlayerPool.PITCHER, PlayerPool.STARTER, PlayerPool.RELIEVER)
                ]
            else:
                results = [p for p in results if p.pool == pool_enum]
        if position:
            results = [p for p in results if position in p.positions]
        if search:
            query = fold(search)
            results = [p for p in results if query in fold(p.name)]
        return results

    @property
    def player_count(self) -> int:
        return len(self._players)

    @property
    def as_of(self) -> str | None:
        return self._as_of

    @property
    def ros_status(self) -> str | None:
        return self._ros_status

    @property
    def target_season(self) -> int | None:
        return self._target_season

    @property
    def projection_phase(self) -> str | None:
        return self._projection_phase
