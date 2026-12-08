"""Load the verified Scout board and its matching private pricing comparison as one edition."""
from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock


class PreviewUnavailable(RuntimeError):
    pass


@dataclass
class ScoutEdition:
    board: dict
    prices: dict
    by_id: dict
    dynasty_by_id: dict
    details: dict


def checked_file(path, expected_hash):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError(f"{path.name} failed its approved fingerprint")
    return raw


def save_copy(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load_pair(files, hashes):
    data = [checked_file(p, sha) for p, sha in zip(files, hashes)]
    board, prices, details = map(json.loads, data)
    if board["visibility"] != "private" or any(doc["board_sha256"] != hashes[0] for doc in (prices, details)):
        raise ValueError("private artifacts belong to different Scout boards")
    rows = board["players"]
    by_id = {p["mlbam_id"]: p for p in rows}
    states = Counter(p["listing_state"] for p in rows)
    if len(by_id) != len(rows) or states != board["counts"] or not all(type(pid) is int for pid in by_id):
        raise ValueError("incomplete or duplicate Scout membership")
    ranks = []
    for row in rows:
        rank = row["clean_rank"]
        if row["listing_state"] == "ranked":
            if type(rank) is not int:
                raise ValueError("invalid clean Scout rank")
            ranks.append(rank)
        elif rank is not None:
            raise ValueError("unranked Scout player has a rank")
    if sorted(ranks) != list(range(1, states["ranked"] + 1)):
        raise ValueError("clean Scout ranks are incomplete")
    dynasty = {row["id"]: row for row in prices["dynasty"]}
    if len(dynasty) != len(prices["dynasty"]) or not prices["formats"]:
        raise ValueError("incomplete price board")
    for pid, row_id in prices["players"].items():
        if int(pid) not in by_id or row_id not in dynasty or str(dynasty[row_id]["mlbam_id"]) != pid:
            raise ValueError(f"price row does not match Scout player {pid}")
    details_by_id = {int(pid): record for pid, record in details["players"].items()}
    if details_by_id.keys() - by_id.keys():
        raise ValueError("card details include an unknown Scout player")
    names = details.get("display_names", {})
    for pid, name in names.items():
        if int(pid) not in by_id or not isinstance(name, str) or not name.strip():
            raise ValueError("invalid Scout display name")
        by_id[int(pid)]["name"] = name
    for priced in dynasty.values():
        name = names.get(str(priced.get("mlbam_id")))
        if name:
            priced["name"] = name
    return ScoutEdition(board, prices, by_id, dynasty, details_by_id), data


class PrivateScoutStore:
    def __init__(self, board_path, price_path, details_path, cache_dir, board_hash, price_hash, details_hash):
        self.files = (Path(board_path), Path(price_path), Path(details_path))
        self.hashes = (board_hash, price_hash, details_hash)
        # Fingerprints in the filenames keep prior and future editions separate, even across restarts.
        self.cached_files = tuple(Path(cache_dir) / f"{sha}.json" for sha in self.hashes)
        self.edition = None
        self.error = None
        self._stamp = None
        self._lock = RLock()

    def get(self):
        with self._lock:
            try:
                stats = [path.stat() for path in self.files]
                stamp = tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in stats)
                if stamp == self._stamp and self.edition is not None:
                    return self.edition
                self._stamp = stamp
                candidate, raw = load_pair(self.files, self.hashes)
                for path, data, sha in zip(self.cached_files, raw, self.hashes):
                    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                        save_copy(path, data)
                self.edition = candidate
                self.error = None
            except (OSError, ValueError, TypeError, KeyError) as exc:
                if self.error != str(exc):
                    logging.getLogger(__name__).error("Private Scout edition rejected: %s", exc)
                self.error = str(exc)
                # Retry after a missing file reappears, even with its original timestamp.
                if isinstance(exc, OSError):
                    self._stamp = None
                if self.edition is None:
                    try:
                        self.edition, _ = load_pair(self.cached_files, self.hashes)
                    except (OSError, ValueError, TypeError, KeyError) as cache_error:
                        raise PreviewUnavailable("No verified private Scout edition is available.") from cache_error
            return self.edition
