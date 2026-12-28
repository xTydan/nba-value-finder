"""Live side of the data, from ESPN's public site API: schedule, results, box scores of the last hours, rosters, injuries."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import requests

from .common import CODES, LOG, NOW, TEAMS, USER_AGENT, day_number, et_date, iso, parse_time, read_json, team_code, write_json

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ROSTER_HOURS = 6


class ESPNError(RuntimeError):
    pass


def get(path: str, params: dict[str, Any] | None = None, tries: int = 3) -> dict[str, Any]:
    error: Exception | None = None
    for attempt in range(tries):
        try:
            r = requests.get(f"{SITE}/{path}", params=params, timeout=25, headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict):
                return data
            raise ValueError("unexpected answer")
        except (requests.RequestException, ValueError) as exc:
            error = exc
            time.sleep(1.5 * (attempt + 1))
    raise ESPNError(f"ESPN {path}: {error}")


# ---------------------------------------------------------------- schedule and results
def parse_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    comp = (ev.get("competitions") or [{}])[0]
    sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
    codes = {k: team_code(((sides.get(k) or {}).get("team") or {}).get("abbreviation")) for k in ("home", "away")}
    tip = parse_time(comp.get("date") or ev.get("date"))
    if not codes["home"] or not codes["away"] or not tip:
        return None                                      # All-Star teams, or an opponent not known yet
    status = comp.get("status") or ev.get("status") or {}
    kind = status.get("type") or {}
    if kind.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED"):
        return None

    def score(k: str) -> int | None:
        try:
            return int(float(sides[k].get("score")))
        except (KeyError, TypeError, ValueError):
            return None
    state = kind.get("state") or "pre"
    return dict(gid=int(ev["id"]), tip=iso(tip), date_et=et_date(tip), home=codes["home"], away=codes["away"], state=state,
                final=bool(kind.get("completed")) and state == "post", hs=score("home") if state != "pre" else None,
                as_=score("away") if state != "pre" else None, periods=int(status.get("period") or 0), clock=kind.get("shortDetail") or "",
                neutral=bool(comp.get("neutralSite")), stype=int((ev.get("season") or {}).get("type") or 2), season=int((ev.get("season") or {}).get("year") or 0),
                time_known=bool(comp.get("timeValid", True)))


def schedule(now: datetime, back: int, ahead: int) -> list[dict[str, Any]]:
    """Games from `back` days ago to `ahead` days from now (New York dates), sorted by start."""
    first = now - timedelta(days=back)
    days = sorted({et_date(first + timedelta(days=i)) for i in range(back + ahead + 1)})
    out: dict[int, dict[str, Any]] = {}
    for d in days:
        for ev in get("scoreboard", {"dates": d.replace("-", ""), "limit": 50}).get("events") or []:
            g = parse_event(ev)
            if g:
                out[g["gid"]] = g
    return sorted(out.values(), key=lambda g: (g["tip"], g["gid"]))


# ---------------------------------------------------------------- box scores
PAIRS = {"FG": ("fgm", "fga"), "3PT": ("fg3m", "fg3a"), "FT": ("ftm", "fta")}
SINGLE = {"PTS": "pts", "AST": "ast", "TO": "tov", "STL": "stl", "BLK": "blk", "OREB": "oreb", "DREB": "dreb", "PF": "pf"}


def parse_box(data: dict[str, Any], gid: int) -> list[dict[str, Any]]:
    """Rows shaped like the season files (history.finish_players takes both)."""
    rows = []
    for team in (data.get("boxscore") or {}).get("players") or []:
        code = team_code((team.get("team") or {}).get("abbreviation"))
        for block in (team.get("statistics") or [])[:1]:
            names = block.get("names") or block.get("labels") or []
            for a in block.get("athletes") or []:
                who = a.get("athlete") or {}
                if not code or not who.get("id"):
                    continue
                row: dict[str, Any] = dict(gid=gid, pid=int(who["id"]), name=who.get("displayName") or "", team=code, starter=bool(a.get("starter")),
                                           dnp=bool(a.get("didNotPlay")), reason=a.get("reason") or "", position=(who.get("position") or {}).get("abbreviation") or "F",
                                           min=None, **{c: 0.0 for c in SINGLE.values()}, **{c: 0.0 for p in PAIRS.values() for c in p})
                for n, v in zip(names, a.get("stats") or []):
                    v = str(v).strip()
                    if n == "MIN":
                        m = re.fullmatch(r"(\d+)(?::(\d+))?", v)
                        row["min"] = int(m.group(1)) + int(m.group(2) or 0) / 60 if m else None
                    elif n in PAIRS and re.fullmatch(r"\d+-\d+", v):
                        row[PAIRS[n][0]], row[PAIRS[n][1]] = (float(x) for x in v.split("-"))
                    elif n in SINGLE and re.fullmatch(r"\d+(\.\d+)?", v):
                        row[SINGLE[n]] = float(v)
                rows.append(row)
    return rows


def box_scores(gids: list[int]) -> pd.DataFrame:
    """Box scores of finished games that are not in the season files yet."""
    def one(gid: int) -> list[dict[str, Any]]:
        try:
            return parse_box(get("summary", {"event": gid}), gid)
        except ESPNError as exc:
            LOG.warning("%s", exc)
            return []
    with ThreadPoolExecutor(4) as pool:
        rows = [r for part in pool.map(one, gids) for r in part]
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- rosters
def parse_roster(data: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for a in data.get("athletes") or []:
        for p in a.get("items") or [a]:                  # flat list, or grouped by position
            if p.get("id"):
                out.append(dict(pid=int(p["id"]), name=p.get("displayName") or p.get("fullName") or "", position=(p.get("position") or {}).get("abbreviation") or "F"))
    return out


def rosters(codes: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Current rosters, fetched every ROSTER_HOURS; an older copy is used when ESPN does not answer."""
    path = NOW / "rosters.json"
    known = read_json(path, {}) or {}
    now = time.time()
    need = [c for c in codes if c in CODES and now - (known.get(c) or {}).get("at", 0) > ROSTER_HOURS * 3600]

    def one(code: str) -> tuple[str, list[dict[str, Any]]]:
        try:
            return code, parse_roster(get(f"teams/{TEAMS[code][0]}/roster"))
        except ESPNError as exc:
            LOG.warning("%s", exc)
            return code, []
    with ThreadPoolExecutor(4) as pool:
        for code, players in pool.map(one, need):
            if len(players) >= 8:
                known[code] = dict(at=now, players=players)
    if need:
        write_json(path, known)
    return {c: known[c]["players"] for c in codes if c in known}


# ---------------------------------------------------------------- injuries
def comment_status(text: str) -> str | None:
    """ESPN says 'Day-To-Day' where the league says probable, questionable or doubtful; its note usually has the word."""
    t = text.lower()
    if re.search(r"\b(ruled out|will not play|won't play|will miss|is out|remains out|out for|sidelined|inactive)\b", t):
        return "Out"
    for word in ("doubtful", "questionable", "probable"):
        if re.search(rf"\b{word}\b", t):
            return word.capitalize()
    if re.search(r"\b(will play|is available|available to play|cleared to play|will return|not on the injury report|off the injury report)\b", t):
        return "Available"
    return None


def parse_injuries(data: dict[str, Any]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for team in data.get("injuries") or []:
        for i in team.get("injuries") or []:
            who = i.get("athlete") or {}
            pid = who.get("id")
            if not pid:                                 # the id is only in the links of the player's pages
                found = [m.group(1) for ln in who.get("links") or [] for m in [re.search(r"/id/(\d+)", str(ln.get("href")))] if m]
                pid = found[0] if found else None
            if not pid:
                continue
            details = i.get("details") or {}
            note = str(i.get("shortComment") or "")
            listed = str(i.get("status") or "")
            # "Out" often stands next to "is questionable for Sunday's game": out until then, open for that game
            status = comment_status(note) or ("Out" if listed.lower() in ("out", "suspension", "suspended") else "Day-To-Day")
            if listed.lower() in ("probable", "questionable", "doubtful", "available"):
                status = listed.capitalize()
            why = " ".join(str(details.get(k) or "") for k in ("side", "type", "detail") if details.get(k) and details.get(k) != "Not Specified")
            out[int(pid)] = dict(name=who.get("displayName") or "", team=team_code(team.get("displayName")), status=status, listed=listed, why=why.strip(),
                                 returns=details.get("returnDate"), updated=i.get("date"), note=note[:240])
    return out


def injuries() -> dict[int, dict[str, Any]]:
    return parse_injuries(get("injuries"))


__all__ = ["schedule", "box_scores", "rosters", "injuries", "ESPNError", "parse_event", "parse_box", "parse_roster", "parse_injuries", "comment_status", "day_number"]
