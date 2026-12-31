"""Who will play: chance of every player to take part in a game, from the league's injury report and from ESPN.

The league publishes its injury report every 15 minutes as a PDF; ESPN has a news-style list. The chances below were measured
on 106,000 games of regular players since 2021: how often a player with a given status, seen a given number of hours before
the start, really played.
"""
from __future__ import annotations

import io
import logging
import re
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
import requests

from .common import CODES, ET, LOG, TEAMS, USER_AGENT, name_key, parse_time, team_name

HOURS = [0.5, 2.0, 5.0, 10.0, 24.0]
PLAYS = {"None": [0.989, 0.985, 0.981, 0.961, 0.956], "Available": [0.991, 0.991, 0.991, 0.987, 0.986], "Probable": [0.955, 0.955, 0.948, 0.915, 0.915],
         "Day-To-Day": [0.62, 0.60, 0.60, 0.62, 0.65], "Questionable": [0.60, 0.51, 0.51, 0.52, 0.54], "Doubtful": [0.01, 0.015, 0.02, 0.05, 0.05],
         "Out": [0.0, 0.0, 0.001, 0.006, 0.009]}
# chance to play the next game after so many missed in a row with an injury (29,000 cases since 2021/22)
MISSED = [1, 2, 3, 4, 5.5, 7.5, 11.5, 19, 30]
RETURNS = [0.48, 0.27, 0.19, 0.14, 0.11, 0.09, 0.066, 0.05, 0.026]
UNCERTAIN = (0.03, 0.90)            # chances in between are played through as separate line-ups
KNOWN_HOURS = 3.0                   # so close to the start ESPN's list is enough when the league's report cannot be read
LAST_HOUR = 1.0                     # and by now everything is known, whatever the report looks like
# The second of two nights: teams hand in their report for it only on the day (by 1 pm), and until then a regular who is not
# on any list sits out in 12% of the games, not in 2%. Whoever has rested before does it again: 4 of 4 for some stars.
# Chance to sit = (nights missed + REST[0]) / (nights + REST[1]), earlier seasons fade by REST[2]. Fitted on 14,585 nights.
REST = (0.86, 6.55, 0.5)
REGULAR = 20.0                      # minutes per game
REPORT = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{}.pdf"
STATUSES = "Out|Doubtful|Questionable|Probable|Available"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def chance(status: str, hours: float) -> float:
    return float(np.interp(max(hours, 0.0), HOURS, PLAYS.get(status, PLAYS["None"])))


# ---------------------------------------------------------------- the league's report
def parse_report(text: str) -> dict[tuple[str, str], dict[str, Any]]:
    """{(game date, team): {"submitted": bool, "players": {name key: (status, reason)}}} from the text of the PDF."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    names = {re.sub(r"\s+", "", team_name(c)).lower(): c for c in CODES}
    names["losangelesclippers"] = "LAC"
    day = team = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or re.match(r"(Injury\s*Report:|Page\s*\d|Game\s*Date)", line):
            continue
        m = re.match(r"(\d{2})/(\d{2})/(\d{4})\s*", line)
        if m:
            day, line = f"{m[3]}-{m[1]}-{m[2]}", line[m.end():]
        line = re.sub(r"^\d{1,2}:\d{2}\s*\(ET\)\s*", "", line)
        line = re.sub(r"^[A-Z]{3}@[A-Z]{3}\s*", "", line)
        flat = re.sub(r"\s+", "", line).lower()
        hit = next((n for n in names if flat.startswith(n)), None)
        if hit:
            team = names[hit]
            i = used = 0
            while used < len(hit):                       # cut the team name, whatever the spacing
                used += not line[i].isspace()
                i += 1
            line = line[i:].strip()
        if not day or not team:
            continue
        entry = out.setdefault((day, team), dict(submitted=True, players={}))
        if re.match(r"NOT\s*YET\s*SUBMITTED", line):
            entry["submitted"] = False
            continue
        p = re.match(rf"(?P<last>[^,]+),\s*(?P<first>.+?)\s*(?P<status>{STATUSES})(?=\s|$|[A-Z-])\s*(?P<why>.*)$", line)
        if p:
            first = re.sub(r"(?<=[a-z.])(?=[A-Z])", " ", p["first"])
            entry["players"][name_key(f"{first} {p['last']}")] = (p["status"], p["why"].strip())
    return out


def league_report(now: datetime) -> tuple[dict[tuple[str, str], dict[str, Any]], str | None]:
    """The newest published report (tries the last two hours) and its time, or nothing when it cannot be read."""
    try:
        import pdfplumber
    except ImportError:
        return {}, None
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    t = now.astimezone(ET).replace(second=0, microsecond=0)
    t -= timedelta(minutes=t.minute % 15)
    for _ in range(9):
        try:
            r = requests.get(REPORT.format(t.strftime("%Y-%m-%d_%I_%M%p")), timeout=20, headers={"User-Agent": USER_AGENT})
            if r.ok and r.content[:4] == b"%PDF":
                with pdfplumber.open(io.BytesIO(r.content)) as pdf:
                    found = parse_report("\n".join(page.extract_text(x_tolerance=2) or "" for page in pdf.pages))
                if found:
                    return found, t.isoformat()
        except Exception as exc:                         # any broken PDF: the older report or ESPN is used
            LOG.warning("Injury report %s: %s", t, exc)
        t -= timedelta(minutes=15)
    return {}, None


# ---------------------------------------------------------------- ESPN's list for one game
def about_game(entry: dict[str, Any], date_et: str) -> bool | None:
    """Does ESPN's note speak about this very game ("ruled out for Sunday's game")? None when it names no day."""
    updated = parse_time(entry.get("updated"))
    said = [i for i, d in enumerate(WEEKDAYS) if re.search(rf"\b{d}\b", str(entry.get("note") or "").lower())]
    if not updated or not said:
        return None
    start = updated.astimezone(ET).date()
    game = datetime.fromisoformat(date_et).date()
    return any(start + timedelta(days=(d - start.weekday()) % 7) == game for d in said)


def espn_status(entry: dict[str, Any], date_et: str) -> str:
    """ESPN's entry read for one game date. The word of the note counts for the game it names. For later games the expected
    return date decides; ESPN often writes the next game there when nobody knows, so a player whose date has come is only
    "Waiting": his chance depends on how many games he has missed."""
    status, returns = entry["status"], str(entry.get("returns") or "")[:10]
    if about_game(entry, date_et):
        return status
    if returns > date_et:
        return "Out"
    if "Out" in (status, entry.get("listed")):
        return "Waiting" if returns else "Out"
    return "Day-To-Day"


def waiting_chance(status: str, missed: int, hours: float) -> float:
    """Chance of a player whose status for this very game is not announced yet."""
    open_ = chance("Day-To-Day", hours)
    if missed < 1:
        return open_
    back = float(np.interp(missed, MISSED, RETURNS))
    return back if status == "Waiting" else (back + open_) / 2


def line_ups_known(game: dict[str, Any], league: dict[tuple[str, str], dict[str, Any]], now: datetime) -> bool:
    """Both teams have handed in their injury report for this game: due at 5 pm the day before, on the second of two nights
    only at 1 pm of the day itself. Until then nobody knows who will rest."""
    if all((league.get((game["date_et"], t)) or {}).get("submitted") for t in (game["home"], game["away"])):
        return True
    return parse_time(game["tip"]) - now <= timedelta(hours=LAST_HOUR if league else KNOWN_HOURS)


def rest_risk(games: pd.DataFrame, players: pd.DataFrame, season: int) -> dict[int, float]:
    """Chance of every regular to sit out the second of two nights, from how often he did so before."""
    g = games[games.final & (games.season > season - 5)]
    days = pd.concat([g[["gid", "day", "season", side]].rename(columns={side: "team"}) for side in ("home", "away")]).sort_values(["team", "day"])
    days["next"], days["gap"] = days.groupby("team").gid.shift(-1), days.groupby("team").day.shift(-1) - days.day
    p = players[players.played & (players.season > season - 5)]
    minutes = p.groupby(["season", "pid"]).mm.agg(["mean", "size"])
    first = p[["gid", "pid", "team"]].merge(days[days.gap == 1][["gid", "team", "season", "next"]], on=["gid", "team"]).merge(minutes, left_on=["season", "pid"], right_index=True)
    first = first[(first["mean"] >= REGULAR) & (first["size"] >= 10)]
    took_part = set(zip(p.gid, p.pid))
    w = REST[2] ** (season - first.season)
    sat = np.array([(int(a), b) not in took_part for a, b in zip(first.next, first.pid)], float)
    k, n = (w * sat).groupby(first.pid).sum(), w.groupby(first.pid).sum()
    now = minutes[(minutes["mean"] >= REGULAR) & (minutes["size"] >= 5)]
    regulars = now.loc[season].index if season in now.index.get_level_values(0) else []
    return {int(pid): float((k.get(pid, 0.0) + REST[0]) / (n.get(pid, 0.0) + REST[1])) for pid in regulars}


# ---------------------------------------------------------------- everything together
def players_status(game: dict[str, Any], team: str, roster: list[dict[str, Any]], now: datetime, espn: dict[int, dict[str, Any]],
                   league: dict[tuple[str, str], dict[str, Any]], nightly: dict[tuple[str, int], tuple[str, str]], nba_id: dict[int, int],
                   nba_gid: str | None, missed: dict[int, int] | None = None, rest: dict[int, float] | None = None) -> dict[int, dict[str, Any]]:
    """{player: {"p": chance to play, "status", "why", "source"}} for the roster of one team.

    league   newest report of the league (parse_report)      nightly  last report in the season files (history.official_report)
    rest     only on the second of two nights: chance of the regulars to sit it out (rest_risk)"""
    hours = max(0.0, (parse_time(game["tip"]) - now).total_seconds() / 3600)
    report = league.get((game["date_et"], team)) or {}
    listed = dict(report.get("players") or {}) if report.get("submitted") else {}
    unmatched = set(listed) - {name_key(p["name"]) for p in roster}
    out: dict[int, dict[str, Any]] = {}
    for p in roster:
        pid, key = p["pid"], name_key(p["name"])
        entry = espn.get(pid)
        news = espn_status(entry, game["date_et"]) if entry else None
        fresh = bool(entry) and (t := parse_time(entry.get("updated"))) is not None and now - t < timedelta(hours=12)
        night = nightly.get((nba_gid, nba_id.get(pid))) if nba_gid and pid in nba_id else None
        why = (entry or {}).get("why") or ""
        if key in listed:
            status, note = listed[key]
            source, why = "NBA", note or why
            if news == "Out" and fresh and status != "Out":
                status, source = "Out", "ESPN"           # a scratch newer than the last report
        elif report.get("submitted"):
            status, source = "None", "NBA"
            if news == "Out" and (fresh or unmatched):   # just announced, or his name is written differently in the report
                status, source = "Out", "ESPN"
            elif news and news != "Out" and fresh and about_game(entry, game["date_et"]):
                status, source = news, "ESPN"
        elif news:
            status, source = news, "ESPN"
            if night and night[0] == "Out":
                status, source = "Out", "NBA"
        elif night:
            status, source, why = night[0], "NBA", night[1]
        else:
            status, source = "None", ""
        p_ = waiting_chance(status, (missed or {}).get(pid, 1), hours) if source == "ESPN" and status in ("Waiting", "Day-To-Day") else chance(status, hours)
        if rest and status == "None" and not report.get("submitted") and pid in rest and 1 - rest[pid] < p_:
            p_, status, why = 1 - rest[pid], "Unconfirmed", "drugi mecz z rzędu, raportu jeszcze nie ma"
        out[pid] = dict(p=round(p_, 3), status=status, why=why, source=source, note=(entry or {}).get("note") or "")
    return out


__all__ = ["players_status", "line_ups_known", "rest_risk", "league_report", "parse_report", "chance", "espn_status", "UNCERTAIN", "TEAMS"]
