"""Optional, local-only reader for the private Career Outlook snapshot."""
import hashlib
import json
from datetime import date, datetime
import logging
import math
import threading
from pathlib import Path

from flask import request

LOG = logging.getLogger(__name__)


class Outlook:
    @staticmethod
    def team_label(profile):
        return profile["org"] or {"FA": "Free agent", "REL": "Released",
                                  "RET": "Retired"}[profile["exit"]]

    def __init__(self, source, roster=None, *, release=None):
        self.release = release
        self.failed_stamp = None
        self.roster = Path(roster) if roster else None
        self.as_of = None
        self.source = Path(source)
        self.lock = threading.Lock()
        self.stamp = None
        self.profiles = {}
        self.series = {}
        self.checked = ''
        self.stale = False

    @staticmethod
    def _teams(profiles, state):
        codes = state["teams"]
        clubs = set("ARI ATL BAL BOS CHC CHW CIN CLE COL DET HOU KCR LAA LAD MIA MIL MIN NYM NYY OAK ATH PHI PIT SDP SEA SFG STL TBR TEX TOR WSN".split())
        if codes.keys() != profiles.keys():
            raise ValueError("Incomplete roster update")
        departures = {"DFA": "FA", "REL": "REL", "RET": "RET"}
        latest = {}
        for event in sorted(state.get("recent", []), key=lambda x: (x[0], x[1])):
            latest[str(event[2])] = event
        applied = {}
        for key, code in codes.items():
            pid = key[1:]
            if applied.setdefault(pid, code) != code:
                raise ValueError("Conflicting clubs for a two-way player")
            profile = profiles[key]
            if code in clubs:
                profile["org"] = code
                for field in ("exit", "previous", "departed"):
                    profile.pop(field, None)
            elif code in departures.values():
                move = latest.get(pid)
                if move and departures.get(move[3]) == code and move[4] in clubs:
                    dt = date.fromisoformat(move[0])
                    profile.update(org="", exit=code, previous=move[4],
                                   departed=f"{dt:%b} {dt.day}, {dt.year}")
                elif profile.get("exit") != code or profile["org"]:
                    raise ValueError("Missing departure evidence")
            else:
                raise ValueError("Unknown club")

    def reload(self):
        with self.lock:
            stamp = None
            try:
                info = self.source.stat()
                stamp = (info.st_mtime_ns, info.st_size)
                if self.roster:
                    info = self.roster.stat()
                    stamp += (info.st_mtime_ns, info.st_size)
                if self.failed_stamp == stamp:
                    return
                if self.stamp == stamp and not self.stale:
                    return
                doc = json.loads(self.source.read_bytes())
                if self.release:
                    doc = doc["edition"]
                    if doc["sha256"] != APPROVED_EDITION:
                        raise ValueError("Unapproved forecast package")
                checksum = doc.pop("sha256")
                raw = json.dumps(doc, separators=(",", ":"), sort_keys=True,
                                 ensure_ascii=False, allow_nan=False).encode()
                if (hashlib.sha256(raw).hexdigest() != checksum or doc["schema"] != 1
                        or doc["start"] != 2027 or doc["models"] != {"h": "V18", "p": "V16"}):
                    raise ValueError("Unrecognized Career Outlook edition")
                profiles, series = doc["profiles"], doc["saved"]
                if (profiles.keys() != series.keys() or len(series) != 769
                        or sum(k.startswith("p") for k in series) != 214
                        or len({k[1:] for k in series}) != 768):
                    raise ValueError("Incomplete role set")
                as_of = datetime.fromisoformat(doc["checked"])
                if self.roster:
                    state = json.loads(self.roster.read_bytes())
                    roster_time = datetime.fromisoformat(state["checked"])
                    if roster_time < as_of:
                        raise ValueError("Roster predates this edition")
                    self._teams(profiles, state)
                    as_of = roster_time
                if self.release:
                    self.release.apply(profiles, state if self.roster else None, as_of)
                if not as_of.tzinfo or (self.as_of and as_of < self.as_of):
                    raise ValueError("Outdated roster")
                checked = as_of.strftime("%b %d, %Y · %I:%M %p ET") if as_of.strftime("%z") in ("-0500", "-0400") else as_of.isoformat()
                for key, rows in series.items():
                    if key[0] not in 'hp' or not key[1:].isascii() or not key[1:].isdigit() or key[1] == '0' or profiles[key]['pitch'] != (key[0] == 'p'):
                        raise ValueError('Invalid role')
                    if [y['year'] for y in rows] != list(range(2027, 2037)):
                        raise ValueError('Incomplete years')
                    profile = profiles[key]
                    if (type(profile['age']) is not int or not isinstance(profile['org'], str)
                            or not isinstance(profile['name'], str) or not profile['name'].strip()
                            or bool(profile['org']) == bool(profile.get('exit'))):
                        raise ValueError('Missing age or organization status')
                    if profile.get('exit') and (profile['exit'] not in ('FA','RET','REL') or
                                                not profile.get('previous') or not profile.get('departed')):
                        raise ValueError('Incomplete roster move')
                    metrics = ('K', 'IP') if profile['pitch'] else ('PA','HR','R','RBI','SB','AVG','OPS','HR600')
                    for y in rows:
                        if (set(y) != {'year', 'active', 'annual', 'total'} or type(y['active']) not in (int, float)
                                or not 0 <= y['active'] <= 1):
                            raise ValueError('Invalid availability')
                        for period in ('annual', 'total'):
                            group = y[period]
                            if set(group) != set(metrics):
                                raise ValueError('Invalid metric set')
                            for metric in metrics:
                                values = group[metric]
                                if values is None and metric in ('AVG', 'OPS', 'HR600'):
                                    continue
                                if (not isinstance(values, list) or len(values) != 3 or
                                    not all(type(x) in (float, int) and math.isfinite(x) for x in values)):
                                    raise ValueError('Invalid scenario')
                if self.release:
                    checked = f"{self.release.day} board · Transactions through {state['through'] if self.roster else as_of.date()}"
                self.failed_stamp = None
                self.stale = False
                self.as_of = as_of
                self.profiles, self.series, self.checked = profiles, series, checked
                self.stamp = stamp
            except (OSError, ValueError, TypeError, KeyError, OverflowError, IndexError, AttributeError):
                if not self.stale or self.failed_stamp != stamp:
                    LOG.warning("Rejected Career Outlook update. Retaining prior data if available.",
                                exc_info=True)
                self.failed_stamp = stamp
                self.stale = True

    def outside_board(self, rows, scout_ids):
        """Only identity fields. Existing player cards always take precedence."""
        covered = {str(row.mlbam_id) for row in rows if row.mlbam_id}
        covered.update(map(str, scout_ids))
        self.reload()
        with self.lock:
            result = {}
            for key, profile in self.profiles.items():
                pid = key[1:]
                name = profile.get("name")
                if pid in covered or not name or not pid.isascii() or pid.startswith("0"):
                    continue
                role = "pitcher" if profile["pitch"] else "hitter"
                card_id = f"vc_mlb_{pid}_{role}"
                result[card_id] = dict(
                    id=card_id, mlbam_id=pid, role=role, name=name, key=key,
                    team=self.team_label(profile),
                    position=profile.get("pos") or role.title(),
                )
            return result

    def __call__(self, mlbam, role):
        if request.endpoint != 'player_detail' or request.args.get('mode') != 'dd_dynasty':
            return None
        self.reload()
        roles = {'hitter': 'h', 'pitcher': 'p', 'two_way': 'hp'}.get(role, '')
        with self.lock:
            keys = [s + str(mlbam) for s in roles if s + str(mlbam) in self.series]
            if not keys:
                return {}
            fields = ('pitch', 'age', 'org', 'exit', 'previous', 'departed')
            return {
                'stale': self.stale,
                'profiles': {k: {f: self.profiles[k][f] for f in fields if f in self.profiles[k]} for k in keys},
                'saved': {k: self.series[k] for k in keys},
                'checked': self.checked,
                'team': self.profiles[keys[0]]['org'],
                'club_label': self.team_label(self.profiles[keys[0]]),
            }



APPROVED_EDITION = "04f692980208a07a4f0ec06f9187634435de3239bbd1e66eb4e63956d8017af6"
BASE_BOARD = "b67000ffe2dfe8b27f02dff1721c97c58b76105b59df97bd1dbdeebcd2dda3ec"
ALIASES = {"AZ": "ARI", "CWS": "CHW", "WSH": "WSN", "TB": "TBR",
           "KC": "KCR", "SD": "SDP", "SF": "SFG", "OAK": "ATH"}


def digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


class BoardRelease:
    """Bind to the same verified edition as Dynasty, once per worker."""
    def __init__(self, root, manifest):
        from collections import Counter
        self.day = date.fromisoformat(manifest["release_date"])
        self.board = manifest["files"]["public_dynasty_snapshot.json"]
        data = root / "data"
        meta = json.loads((data / "projections/metadata.json").read_bytes())
        roster = json.loads((data / "models/valucast_mlb_roster_status.json").read_bytes())
        checks = roster["validation"]
        if (meta["target_season"] != 2027 or meta["as_of"] != str(self.day)
                or roster["generated_at"][:10] != str(self.day)
                or roster["artifact"] != "valucast_mlb_roster_status"
                or roster["roster_feed_status"] != "live"
                or not checks["ready_for_public_snapshot"] or checks["blockers"]
                or checks["duplicate_identity_count"]
                or len(roster["profiles"]) != checks["active_roster_profile_count"]):
            raise ValueError("Missing same-day roster or wrong season")
        self.active = {}
        for row in roster["profiles"]:
            pid = str(row["mlbam_id"])
            team = row["team_abbreviation"]
            if not pid.isdigit() or pid in self.active or row["active_mlb_roster"] is not True:
                raise ValueError("Invalid roster identity")
            self.active[pid] = ALIASES.get(team, team)
        counts = Counter(self.active.values())
        if len(counts) != 30 or min(counts.values()) < 18:
            raise ValueError("Missing teams")
        self.clubs = {}
        # Only the last board before #163 can be rehearsed without its new gate.
        if self.board != BASE_BOARD:
            gate = json.loads((data / "mlb/dynasty_eligibility.json").read_bytes())
            gate_teams = {ALIASES.get(team, team) for team in gate["counts"]}
            clubs = {pid: ALIASES.get(team, team) for pid, team in gate["clubs"].items()}
            if (gate["date"] != str(self.day) or len(gate["counts"]) != 30
                    or gate_teams != set(counts) or not clubs or not set(clubs.values()) <= gate_teams):
                raise ValueError("Invalid same-day pitcher eligibility")
            self.clubs = clubs

    def apply(self, profiles, state, checked):
        # Dated moves win ties. Absence alone never implies free agency.
        through = date.fromisoformat(state["through"]) if state else checked.date()
        if state and (through > checked.date() or date.fromisoformat(state["day"]) > checked.date()):
            raise ValueError("Future transaction feed")
        # A feed timestamp alone is not evidence that this player moved.
        # Same-day moves beat roster membership. A later roster membership
        # beats the board, but falling off the active list proves no departure.
        moved = set()
        for event in (state or {}).get("recent", []):
            when = date.fromisoformat(event[0])
            if when > through:
                raise ValueError("Transaction after feed cutoff")
            if when >= self.day:
                moved.add(str(event[2]))
        later = state and date.fromisoformat(state["day"]) > self.day
        active = state.get("active", {}) if later else {}
        for key, profile in profiles.items():
            pid = key[1:]
            if pid in moved or pid in active:
                continue
            team = self.active.get(pid) or self.clubs.get(pid)
            if team and (self.day > checked.date() or not profile.get("exit")):
                profile["org"] = team
                for field in ("exit", "previous", "departed"):
                    profile.pop(field, None)


def open_edition(directory, root, manifest, roster=None):
    directory = Path(directory).resolve()
    if directory.is_relative_to(root.resolve()):
        raise ValueError("Keep Career Outlook outside the web checkout")
    edition = Outlook(directory / "career-outlook-2027.json", roster,
                      release=BoardRelease(root, manifest))
    edition.reload()
    if edition.stale:
        raise ValueError("Incomplete Career Outlook")
    return edition
