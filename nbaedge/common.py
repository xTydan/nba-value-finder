"""Teams, names, times and small file helpers shared by all modules."""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.getenv("NBAEDGE_CACHE", ROOT / "cache"))
PAST, NOW = CACHE / "past", CACHE / "now"        # finished seasons never change; what belongs to the current one does
MODELS = ROOT / "models"
DATA = ROOT / "data"
ET = ZoneInfo("America/New_York")
WARSAW = ZoneInfo("Europe/Warsaw")
DAY0 = date(2016, 1, 1)                 # day numbers used by the model count from here
FIRST_SEASON = 2017                     # season = the year in which it ends (2027 = 2026/27)
USER_AGENT = "NBA-EDGE/1.0 (private research; github.com/xTydan/nba-value-finder)"

LOG = logging.getLogger("nbaedge")

# code: (ESPN id, NBA id, city, nickname, colour)
TEAMS: dict[str, tuple[int, int, str, str, str]] = {
    "ATL": (1, 1610612737, "Atlanta", "Hawks", "#c8102e"), "BKN": (17, 1610612751, "Brooklyn", "Nets", "#3b3f46"),
    "BOS": (2, 1610612738, "Boston", "Celtics", "#008348"), "CHA": (30, 1610612766, "Charlotte", "Hornets", "#008ca8"),
    "CHI": (4, 1610612741, "Chicago", "Bulls", "#ce1141"), "CLE": (5, 1610612739, "Cleveland", "Cavaliers", "#860038"),
    "DAL": (6, 1610612742, "Dallas", "Mavericks", "#0064b1"), "DEN": (7, 1610612743, "Denver", "Nuggets", "#0e2240"),
    "DET": (8, 1610612765, "Detroit", "Pistons", "#1d428a"), "GSW": (9, 1610612744, "Golden State", "Warriors", "#c99700"),
    "HOU": (10, 1610612745, "Houston", "Rockets", "#ce0e2d"), "IND": (11, 1610612754, "Indiana", "Pacers", "#0c2340"),
    "LAC": (12, 1610612746, "LA", "Clippers", "#12173f"), "LAL": (13, 1610612747, "Los Angeles", "Lakers", "#552583"),
    "MEM": (29, 1610612763, "Memphis", "Grizzlies", "#5d76a9"), "MIA": (14, 1610612748, "Miami", "Heat", "#98002e"),
    "MIL": (15, 1610612749, "Milwaukee", "Bucks", "#00471b"), "MIN": (16, 1610612750, "Minnesota", "Timberwolves", "#266092"),
    "NOP": (3, 1610612740, "New Orleans", "Pelicans", "#0a2240"), "NYK": (18, 1610612752, "New York", "Knicks", "#1d428a"),
    "OKC": (25, 1610612760, "Oklahoma City", "Thunder", "#007ac1"), "ORL": (19, 1610612753, "Orlando", "Magic", "#0150b5"),
    "PHI": (20, 1610612755, "Philadelphia", "76ers", "#1d428a"), "PHX": (21, 1610612756, "Phoenix", "Suns", "#29127a"),
    "POR": (22, 1610612757, "Portland", "Trail Blazers", "#e03a3e"), "SAC": (23, 1610612758, "Sacramento", "Kings", "#5a2d81"),
    "SAS": (24, 1610612759, "San Antonio", "Spurs", "#5c6670"), "TOR": (28, 1610612761, "Toronto", "Raptors", "#d91244"),
    "UTA": (26, 1610612762, "Utah", "Jazz", "#4e008e"), "WAS": (27, 1610612764, "Washington", "Wizards", "#e31837"),
}
CODES = sorted(TEAMS)
ESPN_CODE = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
BY_ESPN_ID = {v[0]: k for k, v in TEAMS.items()}
BY_NBA_ID = {v[1]: k for k, v in TEAMS.items()}
NICKNAMES = {re.sub(r"[^a-z0-9]", "", v[3].lower()): k for k, v in TEAMS.items()} | {
    "blazers": "POR", "sixers": "PHI", "wolves": "MIN", "cavs": "CLE", "mavs": "DAL"}


def team_code(value: Any) -> str | None:
    """Our code of a team from any usual spelling: ESPN or NBA abbreviation, nickname, full name."""
    text = str(value or "").strip()
    if not text:
        return None
    code = ESPN_CODE.get(text.upper(), text.upper())
    if code in TEAMS:
        return code
    key = re.sub(r"[^a-z0-9]", "", text.lower())
    if key in NICKNAMES:
        return NICKNAMES[key]
    hits = {c for n, c in NICKNAMES.items() if key.endswith(n)}
    return hits.pop() if len(hits) == 1 else None


def team_name(code: str) -> str:
    return f"{TEAMS[code][2]} {TEAMS[code][3]}"


SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def name_key(name: Any) -> str:
    """'Nikola Jokić' -> 'nikolajokic'; suffixes such as Jr. are left out."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    words = [w for w in re.sub(r"[^a-z ]", "", text.replace("-", " ")).split() if w not in SUFFIXES]
    return "".join(words)


# ---------------------------------------------------------------- time
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip().replace(" ", "T", 1)
    if re.search(r"[+-]\d{2}$", text):
        text += ":00"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def et_date(dt: datetime) -> str:
    """The NBA's game date: the calendar day in New York."""
    return dt.astimezone(ET).strftime("%Y-%m-%d")


def day_number(value: str | date) -> int:
    d = date.fromisoformat(value[:10]) if isinstance(value, str) else value
    return (d - DAY0).days


def season_of(value: str | date | datetime) -> int:
    """Season a game date belongs to, named after the year in which it ends."""
    d = date.fromisoformat(value[:10]) if isinstance(value, str) else value
    return d.year + 1 if d.month >= 9 else d.year


# ---------------------------------------------------------------- files
def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        LOG.warning("Ignoring unreadable %s: %s", path, exc)
        return default


def write_json(path: Path, data: Any, indent: int | None = None) -> None:
    """Write through a temporary file, so a stopped run never leaves half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"), allow_nan=False) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def clean(value: Any, digits: int = 4) -> Any:
    """Plain rounded numbers for JSON; not-a-number becomes None."""
    if value is None:
        return None
    number = float(value)
    return round(number, digits) if number == number and abs(number) != float("inf") else None


__all__ = [n for n in dir() if not n.startswith("_")] + ["timedelta"]
