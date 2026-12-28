"""Finished games: box scores, possessions with the ten players on court, official injury reports.

Source: the public season files of SportsDataverse (github.com/sportsdataverse/sportsdataverse-data), built from ESPN and
NBA Stats and renewed every day. Games that ended after the last renewal are added from ESPN box scores (espn.py).

Three tables come out of it, one row per
  games    finished or scheduled game (id = ESPN id)
  players  player listed in a box score of a finished game, with exact court time from the possessions
  stints   offensive line-up x defensive line-up of a game: possessions and points
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import pandas as pd
import requests

from .common import (BY_NBA_ID, CACHE, CODES, ESPN_CODE, FIRST_SEASON, LOG, NOW, PAST, USER_AGENT, day_number, name_key, read_json, season_of,
                     utcnow, write_json, et_date)

RELEASES = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
FILES = {
    "box": ("espn_nba_player_boxscores", "player_box_{}.parquet"),
    "fixtures": ("espn_nba_schedules", "nba_schedule_{}.parquet"),
    "nba_games": ("nba_stats_schedules", "nba_schedule_{}.parquet"),
    "nba_box": ("nba_stats_player_game_logs", "player_game_logs_{}.csv"),
    "possessions": ("nba_stats_possessions", "nba_possessions_{}.parquet"),
    "reports": ("nba_stats_injury_report", "injury_report_{}.parquet"),
}
TABLES_VERSION = 3                      # raise when the processing below changes
STATS = ["pts", "oreb", "dreb", "ast", "stl", "blk", "tov", "fg3m", "fg3a", "fgm", "fga", "ftm", "fta", "pf"]
POSITION = {"PG": 0, "SG": 0, "G": 0, "SF": 1, "PF": 1, "F": 1, "GF": 1, "C": 2, "FC": 2, "CF": 2}
GAME_COLS = ["gid", "nba_gid", "season", "day", "date_et", "tip", "stype", "neutral", "home", "away", "hs", "as_", "periods", "final"]


class HistoryError(RuntimeError):
    pass


# ---------------------------------------------------------------- downloads
def is_current(season: int) -> bool:
    return season >= season_of(utcnow().date())


def download(kind: str, season: int, max_age_hours: float = 3.0) -> Any:
    """Local path of a season file. Files of past seasons are fetched once, the current one when older than max_age_hours."""
    tag, pattern = FILES[kind]
    path = (NOW / "raw" if is_current(season) else CACHE / "raw") / f"{kind}_{season}.{pattern.rsplit('.', 1)[1]}"
    if path.exists() and (not is_current(season) or time.time() - path.stat().st_mtime < max_age_hours * 3600):
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    url = f"{RELEASES}/{tag}/{pattern.format(season)}"
    for attempt in range(3):
        try:
            with requests.get(url, stream=True, timeout=120, headers={"User-Agent": USER_AGENT}) as r:
                r.raise_for_status()
                with tmp.open("wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
            if tmp.stat().st_size < 1000:
                raise HistoryError(f"{url} is unexpectedly small")
            tmp.replace(path)
            return path
        except (requests.RequestException, OSError, HistoryError) as exc:
            LOG.warning("Download of %s %s failed (%s), attempt %s", kind, season, exc, attempt + 1)
            tmp.unlink(missing_ok=True)
            time.sleep(2 * (attempt + 1))
    if path.exists():
        LOG.warning("Using the older copy of %s %s", kind, season)
        return path
    raise HistoryError(f"Could not download {url}")


# ---------------------------------------------------------------- one season
def _games(season: int) -> pd.DataFrame:
    cols = ["id", "date", "neutral_site", "home_abbreviation", "away_abbreviation", "home_score", "away_score", "season", "season_type",
            "status_type_name", "status_period"]
    e = pd.read_parquet(download("fixtures", season), columns=cols).drop_duplicates("id")
    e["home"], e["away"] = (e[c].replace(ESPN_CODE) for c in ("home_abbreviation", "away_abbreviation"))
    e = e[e.home.isin(CODES) & e.away.isin(CODES) & (e.status_type_name != "STATUS_POSTPONED")].copy()
    tip = pd.to_datetime(e.date, utc=True)
    e["tip"] = tip.dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    e["date_et"] = tip.dt.tz_convert("America/New_York").dt.strftime("%Y-%m-%d")
    e["gid"] = e.id.astype("int64")
    e["day"] = [day_number(d) for d in e.date_et]
    e["final"] = e.status_type_name.eq("STATUS_FINAL")
    e["hs"], e["as_"] = (pd.to_numeric(e[c], errors="coerce").where(e.final) for c in ("home_score", "away_score"))
    e["periods"] = pd.to_numeric(e.status_period, errors="coerce").fillna(0)
    e = e.rename(columns={"season_type": "stype"})
    e["neutral"] = e.neutral_site.fillna(False).astype(bool)
    n = pd.read_parquet(download("nba_games", season))
    n = n[~n.season_type.isin(["preseason", "all-star"])]
    ids = {(d, h, a): g for d, h, a, g in zip(n.game_date.astype(str), n.home_team_abbreviation, n.away_team_abbreviation, n.game_id.astype(str))}
    days = {}
    for (d, h, a), g in ids.items():
        days.setdefault((h, a), []).append((day_number(d), g))
    e["nba_gid"] = [ids.get((d, h, a)) for d, h, a in zip(e.date_et, e.home, e.away)]
    used = set(e.nba_gid.dropna())
    for i in e.index[e.nba_gid.isna() & e.final]:         # a few games are dated one day apart in the two sources
        near = [g for d, g in days.get((e.at[i, "home"], e.at[i, "away"]), []) if g not in used and abs(d - e.at[i, "day"]) <= 2]
        if len(near) == 1:
            e.at[i, "nba_gid"] = near[0]
            used.add(near[0])
    return e[GAME_COLS].sort_values(["day", "gid"]).reset_index(drop=True)


def _stints(season: int, games: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(stints, court time). Points of a stint come with the threes attempted and made, used to remove shooting luck."""
    p = pd.read_parquet(download("possessions", season))
    known = dict(zip(games.nba_gid, games.gid))
    p["gid"] = p.game_id.astype(str).map(known)
    p = p[p.gid.notna()].copy()
    p["gid"] = p.gid.astype("int64")
    p = p.sort_values(["gid", "period", "possession_number"], kind="stable")
    length = np.where(p.period <= 4, 720.0, 300.0)
    prev = p.groupby(["gid", "period"], sort=False).end_seconds_remaining.shift(1).to_numpy()
    start = np.where(np.isnan(prev), length, prev)
    end = np.where(~p.duplicated(["gid", "period"], keep="last"), 0.0, p.end_seconds_remaining)
    p["sec"] = np.clip(start - end, 0, None)
    p["n"] = p.count_as_possession.astype(int)
    off = np.sort(p[[f"off_player_{i}" for i in range(1, 6)]].to_numpy("int64"), axis=1)
    dfn = np.sort(p[[f"def_player_{i}" for i in range(1, 6)]].to_numpy("int64"), axis=1)
    for i in range(5):
        p[f"o{i}"], p[f"d{i}"] = off[:, i], dfn[:, i]
    p["garbage"] = p.is_garbage_time.astype(bool)
    p["cs"] = np.where(p.garbage, 0.0, p.sec)                 # competitive seconds
    time_rows = []
    for side in "od":
        for i in range(5):
            t = p.groupby(["gid", f"{side}{i}"]).agg(sec=("sec", "sum"), cs=("cs", "sum"), n=("n", "sum")).reset_index()
            t = t.rename(columns={f"{side}{i}": "nid"})
            t["po"] = t.n if side == "o" else 0
            time_rows.append(t)
    court = pd.concat(time_rows).groupby(["gid", "nid"])[["sec", "cs", "po"]].sum().reset_index()
    total = p.groupby("gid").agg(game_sec=("sec", "sum"), game_cs=("cs", "sum")).reset_index()
    court = court.merge(total, on="gid")
    keys = ["gid", "offense_team_id"] + [f"o{i}" for i in range(5)] + [f"d{i}" for i in range(5)] + ["garbage"]
    s = p.groupby(keys, sort=False).agg(n=("n", "sum"), pts=("points", "sum"), fg3a=("fg3a", "sum"), fg3m=("fg3m", "sum")).reset_index()
    s["off"] = s.offense_team_id.map(BY_NBA_ID)
    s = s.merge(games[["gid", "day", "season", "home", "neutral"]], on="gid")
    s["hf"] = np.where(s.neutral, 0.0, np.where(s.off == s.home, 1.0, -1.0))
    return s.drop(columns=["offense_team_id", "home", "neutral"]).sort_values(["day", "gid"], kind="stable").reset_index(drop=True), court


BOX = {"game_id": "gid", "athlete_id": "pid", "athlete_display_name": "name", "team_abbreviation": "team", "minutes": "min",
       "points": "pts", "offensive_rebounds": "oreb", "defensive_rebounds": "dreb", "assists": "ast", "steals": "stl", "blocks": "blk",
       "turnovers": "tov", "three_point_field_goals_made": "fg3m", "three_point_field_goals_attempted": "fg3a", "field_goals_made": "fgm",
       "field_goals_attempted": "fga", "free_throws_made": "ftm", "free_throws_attempted": "fta", "fouls": "pf", "starter": "starter",
       "did_not_play": "dnp", "reason": "reason", "athlete_position_abbreviation": "position"}


def finish_players(a: pd.DataFrame, games: pd.DataFrame, court: pd.DataFrame | None) -> pd.DataFrame:
    """Common last step for the season files and for box scores taken directly from ESPN.

    mm  minutes played            nm  minutes per 48 competitive minutes (no garbage time, no overtime)
    po  offensive possessions on court"""
    a = a.merge(games[["gid", "season", "day", "date_et", "stype", "home", "away", "periods"]], on="gid")
    a["opp"] = np.where(a.team == a.home, a.away, a.home)
    a["home_f"] = (a.team == a.home).astype(int)
    a["min"] = pd.to_numeric(a["min"], errors="coerce")
    a["dnp"] = a.dnp.fillna(False).astype(bool)
    a["played"] = ~a.dnp & (a["min"].fillna(0) > 0)
    coach = a.reason.fillna("").str.upper().str.contains("COACH")
    a["avail"] = a.played | (a.dnp & coach)
    a["pos"] = a.position.map(POSITION).fillna(1).astype(int)
    a["starter"] = a.starter.fillna(False).astype(bool)
    if court is not None and "nid" in a:
        a = a.merge(court, on=["gid", "nid"], how="left")
    else:
        a["sec"] = a["cs"] = a["po"] = a["game_sec"] = a["game_cs"] = np.nan
    game_min = np.where(a.game_sec.notna(), a.game_sec / 60, 48.0 + 5.0 * np.clip(a.periods - 4, 0, None))
    mm = np.where(a.sec.notna(), a.sec / 60, a["min"].fillna(0))
    a["mm"] = np.where(a.played, np.maximum(mm, 0.4), 0.0)
    a["po"] = np.where(a.played, np.where(a.po.notna(), a.po, a.mm * 2.07), 0.0)
    share = np.where(a.game_cs.fillna(0) > 1800, 48 * a.cs.fillna(0) / a.game_cs.where(a.game_cs > 0), a.mm * 48 / game_min)
    a["nm"] = np.where(a.played, share, 0.0)
    for c in STATS:
        a[c] = pd.to_numeric(a[c], errors="coerce").fillna(0.0)
    keep = ["gid", "season", "day", "date_et", "stype", "pid", "nid", "name", "team", "opp", "home_f", "pos", "starter", "played", "avail",
            "mm", "nm", "po", *STATS]
    return a[keep]


def _players(season: int, games: pd.DataFrame, court: pd.DataFrame) -> pd.DataFrame:
    a = pd.read_parquet(download("box", season), columns=list(BOX)).rename(columns=BOX)
    a = a[a.pid.notna() & a.gid.isin(games.gid)].copy()
    a["pid"], a["gid"] = a.pid.astype("int64"), a.gid.astype("int64")
    a["team"] = a.team.replace(ESPN_CODE)
    a = a.drop_duplicates(["gid", "pid"])
    # NBA ids of the players: the same name in the same game, else the same line of statistics
    n = pd.read_csv(download("nba_box", season), dtype={"game_id": str}, low_memory=False,
                    usecols=["game_id", "player_id", "player_name", "team_abbreviation", "min", "pts", "reb", "ast", "fga", "fta", "tov", "stl", "blk", "pf"])
    n["gid"] = n.game_id.map(dict(zip(games.nba_gid, games.gid)))
    n = n[n.gid.notna()]
    by_name = {(int(g), t, name_key(p)): i for g, t, p, i in zip(n.gid, n.team_abbreviation, n.player_name, n.player_id)}
    a["nid"] = [by_name.get((g, t, name_key(p))) for g, t, p in zip(a.gid, a.team, a.name)]
    line = ["pts", "ast", "fga", "fta", "tov", "stl", "blk", "pf"]
    rest = a[a.nid.isna() & a["min"].gt(0)]
    if len(rest):
        table: dict[tuple, set] = {}
        for row in n[["gid", "team_abbreviation", *line, "player_id"]].itertuples(index=False):
            table.setdefault(tuple(row[:-1]), set()).add(row[-1])
        votes: dict[int, dict[int, int]] = {}
        for row in rest[["pid", "gid", "team", *line]].itertuples(index=False):
            for i in table.get(tuple(row[1:]), ()):
                votes.setdefault(row[0], {})[i] = votes.setdefault(row[0], {}).get(i, 0) + 1
        found = {p: max(v, key=v.get) for p, v in votes.items() if max(v.values()) >= 2}
        a["nid"] = a.nid.where(a.nid.notna(), a.pid.map(found))
    # one NBA id per player for the whole season, also in games where the names were written differently
    one = a.dropna(subset=["nid"]).groupby("pid").nid.agg(lambda x: x.value_counts().index[0])
    a["nid"] = a.pid.map(one)
    return finish_players(a, games, court)


def season_tables(season: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The three tables of a season. A past season is processed once, the current one whenever a source file is renewed."""
    sign: dict[str, Any] = {"version": TABLES_VERSION}
    if is_current(season):
        paths = {k: download(k, season) for k in ("fixtures", "nba_games", "box", "nba_box", "possessions")}
        sign |= {k: [p.stat().st_size, int(p.stat().st_mtime)] for k, p in paths.items()}
    base = NOW if is_current(season) else PAST
    meta = base / f"{season}.json"
    files = [base / f"{t}_{season}.parquet" for t in ("games", "players", "stints")]
    if read_json(meta) == sign and all(f.exists() for f in files):
        return tuple(pd.read_parquet(f) for f in files)  # type: ignore[return-value]
    games = _games(season)
    stints, court = _stints(season, games)
    players = _players(season, games, court)
    base.mkdir(parents=True, exist_ok=True)
    for f, t in zip(files, (games, players, stints)):
        t.to_parquet(f, index=False)
    write_json(meta, sign)
    LOG.info("Season %s: %s games (%s final), %s player rows, %s stints", season, len(games), int(games.final.sum()), len(players), len(stints))
    return games, players, stints


def load(first: int = FIRST_SEASON, last: int | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    last = last or season_of(utcnow().date())
    parts = [season_tables(s) for s in range(first, last + 1)]
    games, players, stints = (pd.concat([p[i] for p in parts], ignore_index=True) for i in range(3))
    # the newest NBA id of a player also serves the seasons in which he was not matched
    ids = players.dropna(subset=["nid"]).drop_duplicates("pid", keep="last").set_index("pid").nid
    players["nid"] = players.nid.fillna(players.pid.map(ids))
    players = players.sort_values(["day", "gid", "team", "pid"], kind="stable").reset_index(drop=True)
    return games, players, stints


# ---------------------------------------------------------------- official injury reports
def official_report(season: int, nba_gids: list[str], before: Any | None = None) -> dict[tuple[str, int], tuple[str, str]]:
    """{(NBA game id, NBA player id): (status, reason)} from the newest official report of each team, optionally only from
    reports published before a moment (New York time without zone, as in the file)."""
    try:
        r = pd.read_parquet(download("reports", season), columns=["report_datetime", "game_id", "team_id", "person_id", "current_status", "reason"])
    except (HistoryError, OSError, ValueError) as exc:
        LOG.warning("No official injury reports: %s", exc)
        return {}
    r = r[r.game_id.notna()]
    r["game_id"] = r.game_id.astype(str).str.zfill(10)
    r = r[r.game_id.isin(set(nba_gids))]
    r["when"] = pd.to_datetime(r.report_datetime)
    if before is not None:
        r = r[r.when <= before]
    if r.empty:
        return {}
    newest = r.groupby(["game_id", "team_id"]).when.transform("max")
    r = r[(r.when == newest) & r.person_id.notna() & r.current_status.notna()]
    return {(g, int(p)): (s, str(why or "")) for g, p, s, why in zip(r.game_id, r.person_id, r.current_status, r.reason)}


__all__ = ["load", "season_tables", "official_report", "download", "finish_players", "HistoryError", "STATS", "POSITION", "et_date"]
