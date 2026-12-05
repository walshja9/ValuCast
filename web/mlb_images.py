"""Display identities for MLB headshots, team marks and card stripes."""
import re

from web.buy_score import TEAM_IDS


TEAM_ALIASES = {
    "KCR": "KC",
    "SD": "SDP",
    "SF": "SFG",
    "TB": "TBR",
    "WSH": "WSN",
}
TEAM_NAMES = {
    "ARI": "Arizona Diamondbacks",
    "ATH": "Athletics",
    "ATL": "Atlanta Braves",
    "BAL": "Baltimore Orioles",
    "BOS": "Boston Red Sox",
    "CHC": "Chicago Cubs",
    "CHW": "Chicago White Sox",
    "CIN": "Cincinnati Reds",
    "CLE": "Cleveland Guardians",
    "COL": "Colorado Rockies",
    "DET": "Detroit Tigers",
    "HOU": "Houston Astros",
    "KC": "Kansas City Royals",
    "LAA": "Los Angeles Angels",
    "LAD": "Los Angeles Dodgers",
    "MIA": "Miami Marlins",
    "MIL": "Milwaukee Brewers",
    "MIN": "Minnesota Twins",
    "NYM": "New York Mets",
    "NYY": "New York Yankees",
    "PHI": "Philadelphia Phillies",
    "PIT": "Pittsburgh Pirates",
    "SDP": "San Diego Padres",
    "SEA": "Seattle Mariners",
    "SFG": "San Francisco Giants",
    "STL": "St. Louis Cardinals",
    "TBR": "Tampa Bay Rays",
    "TEX": "Texas Rangers",
    "TOR": "Toronto Blue Jays",
    "WSN": "Washington Nationals",
}

# Mid-tone team colours remain visible against both the Night and Day surfaces.
TEAM_COLORS = {
    "ARI": "#b75462", "ATH": "#42856a", "ATL": "#bc5264", "BAL": "#cd642a",
    "BOS": "#be535d", "CHC": "#537cbe", "CHW": "#7e8796", "CIN": "#c34958",
    "CLE": "#be535d", "COL": "#8c71ac", "DET": "#cb662e", "HOU": "#c76532",
    "KC": "#477dba", "LAA": "#bd4c60", "LAD": "#487fb9", "MIA": "#2986a1",
    "MIL": "#a47b27", "MIN": "#b45161", "NYM": "#c36a36", "NYY": "#737e96",
    "PHI": "#c74c5f", "PIT": "#a87e1e", "SDP": "#9a754f", "SEA": "#388882",
    "SFG": "#c66536", "STL": "#be4e61", "TBR": "#5689ac", "TEX": "#587fba",
    "TOR": "#4783ba", "WSN": "#bc505d",
}


TEAM_CODE_BY_ID = {TEAM_IDS[code]: code for code in TEAM_NAMES}


def team_info(team):
    code = TEAM_CODE_BY_ID.get(team, "") if isinstance(team, int) else str(team or "").strip().upper()
    code = TEAM_ALIASES.get(code, code)
    code = {"CWS": "CHW", "OAK": "ATH", "WAS": "WSN", "AZ": "ARI"}.get(code, code)
    return {"id": TEAM_IDS.get(code), "code": code, "color": TEAM_COLORS.get(code, "#798596"),
            "name": TEAM_NAMES.get(code, code)}


def headshot_id(player_id):
    match = re.fullmatch(r"(?:vc_mlb_([1-9][0-9]*)_[a-z_]+|([1-9][0-9]*))", str(player_id))
    return (match[1] or match[2]) if match else None


def initials(name):
    words = str(name or "").split()
    return (words[0][0] + (words[-1][0] if len(words) > 1 else "")).upper() if words else ""
