"""Player-specific NBA matchup context.

Uses official NBA Stats LeagueSeasonMatchups when reachable and conservative
position-based box-score context as a separate fallback. Direct assignments are
never presented as certain pre-game defensive matchups.
"""
from __future__ import annotations

import io
import json
import os
import re
import statistics
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any

import httpx

from app.sportsdataverse import _number, current_season_end_year, normalize_name
from app.matchup_context import TEAM_ALIASES

MATCHUP_RELEASE_URL = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/nba_stats_game_matchups/game_matchups_{season_end}.parquet"
TIMEOUT = 60.0
CACHE_TTL_SECONDS = 6 * 60 * 60
DATA_CACHE_DIR = Path(os.getenv("NBA_DATA_CACHE_DIR", "data_cache"))
_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
MIN_LIKELY_DEFENDER_TEAMMATES = 3
MIN_LIKELY_DEFENDER_MATCHUP_MINUTES = 45.0

POSITION_GROUPS = {
    "PG": "G", "SG": "G", "G": "G",
    "SF": "F", "PF": "F", "F": "F", "FC": "F", "GF": "G",
    "C": "C",
}
MARKET_FIELDS = {
    "player_points": ("pts",),
    "player_rebounds": ("reb",),
    "player_assists": ("ast",),
    "player_threes": ("fg3m",),
    "player_steals": ("stl",),
    "player_blocks": ("blk",),
    "player_turnovers": ("tov",),
    "player_points_rebounds": ("pts", "reb"),
    "player_points_assists": ("pts", "ast"),
    "player_rebounds_assists": ("reb", "ast"),
    "player_points_rebounds_assists": ("pts", "reb", "ast"),
    "player_blocks_steals": ("blk", "stl"),
}


ET = ZoneInfo("America/New_York")


def _et_date(value: Any) -> date | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo:
            parsed = parsed.astimezone(ET)
        return parsed.date()
    except ValueError:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None


def _rest_summary(days: set[date], game_day: date | None) -> dict[str, Any]:
    if not game_day:
        return {"rest_days": None, "back_to_back": None, "games_last_7_days": None}
    previous = [day for day in days if day < game_day]
    if not previous:
        return {"rest_days": None, "back_to_back": None, "games_last_7_days": None}
    last_day = max(previous)
    rest_days = max(0, (game_day - last_day).days - 1)
    recent_count = sum(1 for day in previous if 0 < (game_day - day).days <= 7)
    return {
        "rest_days": rest_days,
        "back_to_back": rest_days == 0,
        "games_last_7_days": recent_count,
        "last_game_date": last_day.isoformat(),
    }


def is_confirmed_out_status(value: Any) -> bool:
    """Recognize only explicit unavailable designations, never Q/Doubtful."""
    raw = str(value or "").strip().casefold()
    compact = re.sub(r"[^a-z]", "", raw)
    if compact in {"out", "outforseason", "inactive", "injuredreserve", "suspended"}:
        return True
    return raw == "out" or raw.startswith(("out ", "out-", "out:", "out/", "out("))


def filter_confirmed_out_offers(
    offers: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Remove player props only when the target's current report confirms OUT."""
    kept, excluded = [], []
    for offer in offers:
        context = offer.get("player_matchup") or {}
        target = context.get("target_injury") or {}
        if target.get("confirmed_out") is True:
            excluded.append({
                "player": offer.get("player"),
                "team": offer.get("team") or offer.get("team_abbreviation"),
                "status": target.get("status"),
                "market": offer.get("market"),
            })
        else:
            kept.append(offer)
    return kept, excluded


def _position(value: Any) -> str | None:
    raw = str(value or "").strip().upper()
    return raw if raw in POSITION_GROUPS else None


def _group(value: Any) -> str | None:
    pos = _position(value)
    return POSITION_GROUPS.get(pos) if pos else None


def _parse_result_sets(payload: dict[str, Any]) -> list[dict[str, Any]]:
    sets = payload.get("resultSets") or payload.get("resultSet") or payload.get("result_sets") or []
    if isinstance(sets, dict):
        sets = [sets]
    for result in sets:
        if not isinstance(result, dict):
            continue
        name = str(result.get("name") or result.get("resultSetName") or "").lower()
        if name and "matchup" not in name:
            continue
        headers = result.get("headers") or []
        rows = result.get("rowSet") or result.get("row_set") or []
        if headers and isinstance(rows, list):
            return [dict(zip(headers, row)) for row in rows if isinstance(row, (list, tuple))]
    data_sets = payload.get("data_sets") or {}
    rows = data_sets.get("SeasonMatchups") or data_sets.get("season_matchups") or []
    if rows and isinstance(rows[0], dict):
        return rows
    return []


def _team_maps(logs: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, str]]:
    abbr_to_id: dict[str, str] = {}
    name_to_abbr: dict[str, str] = {}
    for row in logs:
        abbr = str(row.get("team_abbreviation") or "").strip().upper()
        team_id = str(row.get("team_id") or "").strip()
        if abbr and team_id:
            abbr_to_id[abbr] = team_id
            name_to_abbr[normalize_name(row.get("team_name") or row.get("team") or abbr)] = abbr
    for abbr, names in TEAM_ALIASES.items():
        name_to_abbr[normalize_name(abbr)] = abbr
        for name in names:
            name_to_abbr[normalize_name(name)] = abbr
    return abbr_to_id, name_to_abbr


def _player_latest_team(offers: list[dict[str, Any]], logs: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    wanted_ids = {str(x.get("player_id") or "").strip() for x in offers if x.get("player_id")}
    wanted_names = {normalize_name(x.get("player")) for x in offers}
    found: dict[str, dict[str, str]] = {}
    for row in sorted(logs, key=lambda x: str(x.get("game_date") or ""), reverse=True):
        pid = str(row.get("player_id") or "").strip()
        name = normalize_name(row.get("player_name"))
        if (pid in wanted_ids or name in wanted_names) and row.get("team_id"):
            key = pid or name
            found.setdefault(key, {
                "team_id": str(row.get("team_id") or ""),
                "team_abbreviation": str(row.get("team_abbreviation") or "").upper(),
                "player_id": pid,
                "player_name": str(row.get("player_name") or ""),
            })
    return found


def _optional_float(value: Any) -> float | None:
    """Parse a provider number without converting missing data into a false zero."""
    try:
        if value in (None, "", "N/A"):
            return None
        parsed = float(value)
        return parsed if parsed == parsed and abs(parsed) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _aggregate_game_matchup_rows(
    source_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Aggregate observed per-game BoxScoreMatchupsV3 rows by player pair/team."""
    grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for raw in source_rows:
        season_type = str(raw.get("season_type_id") or "").strip()
        if season_type and season_type != "2":
            continue
        off_id = str(raw.get("off_person_id") or "").strip()
        def_id = str(raw.get("def_person_id") or "").strip()
        off_team_id = str(raw.get("off_team_id") or "").strip()
        def_team_id = str(raw.get("def_team_id") or "").strip()
        if not (off_id and def_id and off_team_id and def_team_id):
            continue
        key = (off_id, def_id, off_team_id, def_team_id)
        item = grouped.setdefault(key, {
            "off_player_id": off_id,
            "off_player_name": " ".join(
                str(raw.get(k) or "").strip()
                for k in ("off_first_name", "off_family_name")
            ).strip() or str(raw.get("off_name_i") or ""),
            "off_team_id": off_team_id,
            "def_player_id": def_id,
            "def_player_name": " ".join(
                str(raw.get(k) or "").strip()
                for k in ("def_first_name", "def_family_name")
            ).strip() or str(raw.get("def_name_i") or ""),
            "def_team_id": def_team_id,
            "_games": set(),
            "_last_game_date": None,
            "_missing": set(),
            "_minutes": 0.0,
            "_points": 0.0,
            "_assists": 0.0,
            "_turnovers": 0.0,
            "_blocks": 0.0,
            "_fgm": 0.0,
            "_fga": 0.0,
            "_fg3m": 0.0,
            "_fg3a": 0.0,
        })
        game_id = str(raw.get("game_id") or "").strip()
        if game_id:
            item["_games"].add(game_id)
        game_date = str(raw.get("game_date") or "").strip()[:10]
        if game_date and (item["_last_game_date"] is None or game_date > item["_last_game_date"]):
            item["_last_game_date"] = game_date
        seconds = _optional_float(raw.get("matchup_minutes_sort"))
        if seconds is None:
            raw_minutes = str(raw.get("matchup_minutes") or "")
            if ":" in raw_minutes:
                mm, ss = raw_minutes.split(":", 1)
                parsed_mm, parsed_ss = _optional_float(mm), _optional_float(ss)
                seconds = parsed_mm * 60 + parsed_ss if parsed_mm is not None and parsed_ss is not None else None
            else:
                parsed_minutes = _optional_float(raw_minutes)
                seconds = parsed_minutes * 60 if parsed_minutes is not None else None
        if seconds is None:
            item["_missing"].add("minutes")
        else:
            item["_minutes"] += seconds / 60.0
        for field, metric in (
            ("player_points", "points"),
            ("matchup_assists", "assists"),
            ("matchup_turnovers", "turnovers"),
            ("matchup_blocks", "blocks"),
            ("matchup_field_goals_made", "fgm"),
            ("matchup_field_goals_attempted", "fga"),
            ("matchup_three_pointers_made", "fg3m"),
            ("matchup_three_pointers_attempted", "fg3a"),
        ):
            value = _optional_float(raw.get(field))
            if value is None:
                item["_missing"].add(metric)
            else:
                item[f"_{metric}"] += value

    output = []
    for item in grouped.values():
        output.append({
            "off_player_id": item["off_player_id"],
            "off_player_name": item["off_player_name"],
            "off_team_id": item["off_team_id"],
            "def_player_id": item["def_player_id"],
            "def_player_name": item["def_player_name"],
            "def_team_id": item["def_team_id"],
            "gp": len(item["_games"]),
            "last_game_date": item["_last_game_date"],
            "matchup_min": round(item["_minutes"], 2) if "minutes" not in item["_missing"] else None,
            "player_pts": round(item["_points"], 2) if "points" not in item["_missing"] else None,
            "matchup_ast": round(item["_assists"], 2) if "assists" not in item["_missing"] else None,
            "matchup_tov": round(item["_turnovers"], 2) if "turnovers" not in item["_missing"] else None,
            "matchup_blk": round(item["_blocks"], 2) if "blocks" not in item["_missing"] else None,
            "matchup_fg_pct": round(item["_fgm"] / item["_fga"], 4)
                if "fgm" not in item["_missing"] and "fga" not in item["_missing"] and item["_fga"] else None,
            "matchup_fg3m": round(item["_fg3m"], 2) if "fg3m" not in item["_missing"] else None,
            "matchup_fg3a": round(item["_fg3a"], 2) if "fg3a" not in item["_missing"] else None,
        })
    return output


def fetch_defensive_matchups(
    offers: list[dict[str, Any]], logs: list[dict[str, Any]],
    positions: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load current-season, per-game NBA defender matchups from SportsDataverse.

    The release is built from official NBA BoxScoreMatchupsV3 captures. Unlike
    the NBA Stats season aggregate, every row carries the teams from that
    actual game, so historical trades cannot be misattributed to a current team.
    """
    abbr_to_id, name_to_abbr = _team_maps(logs)
    latest = _player_latest_team(offers, logs)
    positions = positions or {}
    opponent_ids: set[str] = set()
    for offer in offers:
        player_id = str(offer.get("player_id") or "").strip()
        player_name = normalize_name(offer.get("player"))
        player = latest.get(player_id) or latest.get(player_name)
        pos_data = positions.get(player_id) or positions.get(player_name) or {}
        own = pos_data.get("team_abbreviation") or (player or {}).get("team_abbreviation")
        if not own:
            continue
        home = name_to_abbr.get(normalize_name(offer.get("home_team")))
        away = name_to_abbr.get(normalize_name(offer.get("away_team")))
        opponent = away if own == home else home if own == away else None
        if opponent and opponent in abbr_to_id:
            opponent_ids.add(abbr_to_id[opponent])

    season_end = current_season_end_year()
    season = f"{season_end - 1}-{str(season_end)[-2:]}"
    failures: list[str] = []
    all_rows: list[dict[str, Any]] = []
    fetched = False
    cache_hit = False
    if not opponent_ids:
        return [], {
            "provider": "SportsDataverse nba_stats_game_matchups",
            "source": "NBA Stats BoxScoreMatchupsV3",
            "season": season, "opponent_teams_requested": 0,
            "teams_fetched": 0, "teams_cached": 0, "matchup_rows": 0,
            "mapped_defender_rows": 0, "failures": [],
            "note": "No opponent teams resolved from the current prop board.",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

    key = (season, "GAME")
    cached = _CACHE.get(key)
    cache_path = DATA_CACHE_DIR / f"nba_game_matchups_{season_end}.json"
    if cached and time.monotonic() - cached[0] < CACHE_TTL_SECONDS:
        all_rows = cached[1]
        cache_hit = True
    else:
        try:
            if cache_path.is_file() and time.time() - cache_path.stat().st_mtime < CACHE_TTL_SECONDS:
                disk_rows = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(disk_rows, list) and disk_rows:
                    all_rows = disk_rows
                    _CACHE[key] = (time.monotonic(), all_rows)
                    cache_hit = True
        except (OSError, ValueError, TypeError):
            pass

    if not cache_hit:
        url = MATCHUP_RELEASE_URL.format(season_end=season_end)
        try:
            response = httpx.get(
                url, timeout=TIMEOUT, follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (compatible; NBA-Value-Finder/1.0)"},
            )
            response.raise_for_status()
            import pyarrow.parquet as parquet

            table = parquet.read_table(io.BytesIO(response.content))
            # The matchup release is keyed by game_id; join the authoritative
            # US/Eastern game date from the same-season player game-log feed.
            game_dates: dict[str, str] = {}
            for log in logs:
                game_id = str(log.get("game_id") or "").strip()
                game_date = str(log.get("game_date") or "").strip()[:10]
                if game_id and game_date and game_date > game_dates.get(game_id, ""):
                    game_dates[game_id] = game_date
            source_rows = table.to_pylist()
            for source_row in source_rows:
                if not source_row.get("game_date"):
                    source_row["game_date"] = game_dates.get(str(source_row.get("game_id") or "").strip())
            all_rows = _aggregate_game_matchup_rows(source_rows)
            if not all_rows:
                failures.append("SportsDataverse game matchups: release contained no usable regular-season rows")
            else:
                fetched = True
                _CACHE[key] = (time.monotonic(), all_rows)
                try:
                    DATA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    temporary = cache_path.with_suffix(".json.tmp")
                    temporary.write_text(json.dumps(all_rows, separators=(",", ":")), encoding="utf-8")
                    temporary.replace(cache_path)
                except OSError:
                    pass
        except Exception as exc:
            failures.append(f"SportsDataverse game matchups: {type(exc).__name__}")

    slate_rows = [
        row for row in all_rows
        if str(row.get("def_team_id") or "") in opponent_ids
    ]
    return slate_rows, {
        "provider": "SportsDataverse nba_stats_game_matchups",
        "source": "NBA Stats BoxScoreMatchupsV3",
        "season": season,
        "opponent_teams_requested": len(opponent_ids),
        "teams_fetched": 1 if fetched else 0,
        "teams_cached": 1 if cache_hit else 0,
        "mapped_defender_rows": len(all_rows),
        "matchup_rows": len(slate_rows),
        "failures": failures,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "note": "Observed player-vs-defender pairings from completed games; not a prediction of the next game's assignment.",
    }


def _row_position(
    player_id: Any, positions: dict[str, dict[str, Any]], player_name: Any = None,
) -> str | None:
    record = positions.get(str(player_id or "")) or positions.get(normalize_name(player_name)) or {}
    return _position(record.get("position"))


def _build_position_allowed(
    logs: list[dict[str, Any]], positions: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, list[float]]], dict[str, dict[str, int]]]:
    """Aggregate opponent box-score production by position and team-game."""
    by_game: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for row in logs:
        game_id = str(row.get("game_id") or "").strip()
        team_id = str(row.get("team_id") or "").strip()
        minutes = _number(row, "min")
        if minutes is None:
            minutes = _number(row, "minutes")
        if game_id and team_id and minutes is not None and minutes > 0:
            by_game[game_id][team_id].append(row)

    values: dict[str, dict[str, list[tuple[str, str, float]]]] = defaultdict(lambda: defaultdict(list))
    games: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for game_id, teams in by_game.items():
        if len(teams) != 2:
            continue
        team_ids = list(teams)
        for defense_id, offense_id in ((team_ids[0], team_ids[1]), (team_ids[1], team_ids[0])):
            grouped: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
            grouped_minutes: dict[str, float] = defaultdict(float)
            seen_fields: dict[str, dict[str, bool]] = defaultdict(lambda: defaultdict(lambda: True))
            for row in teams[offense_id]:
                pid = str(row.get("player_id") or "")
                pos = _row_position(pid, positions, row.get("player_name"))
                group = pos
                if not group:
                    continue
                minutes = _number(row, "min")
                if minutes is None:
                    minutes = _number(row, "minutes")
                if minutes is None or minutes <= 0:
                    continue
                grouped_minutes[group] += minutes
                for market, fields in MARKET_FIELDS.items():
                    components = [_number(row, field) for field in fields]
                    if any(value is None for value in components):
                        seen_fields[group][market] = False
                    else:
                        grouped[group][market] += sum(components)
            for group, market_values in grouped.items():
                role_minutes = grouped_minutes.get(group, 0.0)
                if role_minutes <= 0:
                    continue
                for market, total in market_values.items():
                    if seen_fields[group][market]:
                        # Normalize the opposing position's production for
                        # playing time; raw per-team-game totals are distorted
                        # by how many minutes that role happened to receive.
                        per_36 = total / role_minutes * 36.0
                        values[defense_id][group].append((game_id, market, per_36))
                        games[defense_id][group].add(game_id)

    # Convert the internal (game, market, value) tuples into per-market lists.
    result: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    counts: dict[str, dict[str, int]] = defaultdict(dict)
    for team_id, groups in values.items():
        for group, records in groups.items():
            for _game_id, market, val in records:
                result[team_id][f"{group}:{market}"].append(float(val))
            counts[team_id][group] = len(games[team_id][group])
    return result, counts


def _matchup_rows_for_team(rows: list[dict[str, Any]], team_id: str) -> list[dict[str, Any]]:
    return [r for r in rows if str(r.get("def_team_id") or r.get("defteamid") or "") == str(team_id)]


def _num(row: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = row.get(key.lower())
        if value in (None, "", "N/A"):
            continue
        try:
            raw = str(value).strip()
            if ":" in raw:
                minutes, seconds = raw.split(":", 1)
                return float(minutes) + float(seconds) / 60.0
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def enrich_player_matchups(
    offers: list[dict[str, Any]],
    logs: list[dict[str, Any]],
    positions: dict[str, dict[str, Any]],
    matchup_rows: list[dict[str, Any]],
    injuries: list[dict[str, Any]] | None = None,
    player_analysis: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Attach player/position defensive matchup and conservative context adjustments."""
    injuries = injuries or []
    player_analysis = player_analysis or {}
    abbr_to_id, name_to_abbr = _team_maps(logs)
    latest = _player_latest_team(offers, logs)
    # ESPN roster athlete IDs and NBA Stats/SportsDataverse person IDs are
    # different namespaces. Crosswalk positions through normalized roster names.
    position_lookup = dict(positions)
    for row in logs:
        nba_player_id = str(row.get("player_id") or "").strip()
        roster_name = normalize_name(row.get("player_name"))
        roster_position = positions.get(nba_player_id) or positions.get(roster_name)
        if nba_player_id and roster_position:
            position_lookup[nba_player_id] = roster_position
    allowed, allowed_counts = _build_position_allowed(logs, position_lookup)

    # Keep historical matchup rows only for defenders who are still on the
    # opponent's current team. Also calculate their recent rotation role so a
    # former/stale defender is not presented as a likely assignment.
    latest_player_team: dict[str, tuple[str, date]] = {}
    rotation_by_team_player: dict[tuple[str, str], list[tuple[date, float]]] = defaultdict(list)
    for row in logs:
        player_id = str(row.get("player_id") or "").strip()
        team_id = str(row.get("team_id") or "").strip()
        game_date = _et_date(row.get("game_date"))
        if not player_id or not team_id or not game_date:
            continue
        previous = latest_player_team.get(player_id)
        if previous is None or game_date > previous[1]:
            latest_player_team[player_id] = (team_id, game_date)
        minutes = _num(row, "min")
        if minutes is None:
            minutes = _num(row, "minutes")
        if minutes is not None and minutes > 0:
            rotation_by_team_player[(team_id, player_id)].append((game_date, minutes))
    for player_rows in rotation_by_team_player.values():
        player_rows.sort(key=lambda item: item[0], reverse=True)

    def defender_rotation(defender_id: str, team_id: str, before_day: date | None) -> dict[str, Any]:
        rows = [
            (day, minutes)
            for day, minutes in rotation_by_team_player.get((str(team_id), str(defender_id)), [])
            if before_day is None or day < before_day
        ][:10]
        return {
            "games": len(rows),
            "average_minutes": round(statistics.mean(minutes for _, minutes in rows), 1) if rows else None,
        }

    league_position: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for team_id, groups in allowed.items():
        for key, vals in groups.items():
            league_position[key.split(":", 1)[0]][key.split(":", 1)[1]].extend(vals)

    injury_by_team: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for injury in injuries:
        team = (
            name_to_abbr.get(normalize_name(injury.get("team")))
            or name_to_abbr.get(normalize_name(injury.get("team_abbreviation")))
        )
        if team:
            injury_by_team[team].append(injury)

    enriched = []
    direct_count = positional_count = injury_count = likely_count = rest_count = 0
    same_role_history_count = same_role_threshold_count = 0
    max_same_role_players = 0
    max_same_role_minutes = 0.0
    for offer in offers:
        item = dict(offer)
        pid = str(offer.get("player_id") or "").strip()
        pname = normalize_name(offer.get("player"))
        player = latest.get(pid) or latest.get(pname)
        pos_data = position_lookup.get(pid) or position_lookup.get(pname) or {}
        position = _position(pos_data.get("position"))
        own_abbr = pos_data.get("team_abbreviation") or (player or {}).get("team_abbreviation")
        own_team_id = abbr_to_id.get(own_abbr or "") or (player or {}).get("team_id")
        home = name_to_abbr.get(normalize_name(offer.get("home_team")))
        away = name_to_abbr.get(normalize_name(offer.get("away_team")))
        opponent = away if own_abbr == home else home if own_abbr == away else None
        opponent_id = abbr_to_id.get(opponent or "")
        game_day = _et_date(offer.get("commence_time"))
        player_days = {
            parsed for row in logs
            if (str(row.get("player_id") or "").strip() == pid
                or (not pid and normalize_name(row.get("player_name")) == pname))
            if (parsed := _et_date(row.get("game_date"))) is not None
        }
        own_team_days = {
            parsed for row in logs if str(row.get("team_id") or "").strip() == str(own_team_id or "")
            if (parsed := _et_date(row.get("game_date"))) is not None
        }
        opponent_team_days = {
            parsed for row in logs if str(row.get("team_id") or "").strip() == str(opponent_id or "")
            if (parsed := _et_date(row.get("game_date"))) is not None
        }
        if game_day and player_days:
            rest_count += 1
        recent_values = []
        for raw_value in (offer.get("recent_values") or (offer.get("form") or {}).get("recent_values") or []):
            try:
                recent_values.append(float(raw_value))
            except (TypeError, ValueError):
                continue
        recent_l5 = recent_values[:5]
        recent_l10_baseline = offer.get("average_l10")
        if recent_l10_baseline is None:
            recent_l10_baseline = (offer.get("form") or {}).get("average_l10")
        minutes_l10 = _number(offer, "average_minutes_l10")
        if minutes_l10 is None:
            minutes_l10 = _number(offer.get("form") or {}, "average_minutes_l10")
        recent_form = {
            "average_l5": round(statistics.mean(recent_l5), 2) if recent_l5 else None,
            "delta_l5_vs_l10": round(statistics.mean(recent_l5) - float(recent_l10_baseline), 2)
                if recent_l5 and recent_l10_baseline is not None else None,
            "average_minutes_l10": minutes_l10,
            "last_game_date": (offer.get("recent_dates") or (offer.get("form") or {}).get("recent_dates") or [None])[0],
        }
        venue_values: dict[str, list[float]] = {"home": [], "away": []}
        for game in offer.get("recent_games") or (offer.get("form") or {}).get("recent_games") or []:
            venue = str(game.get("home_away") or "").strip().lower()
            venue = "home" if venue in {"home", "vs", "v"} or venue.startswith("vs") else "away" if venue in {"away", "@"} or venue.startswith("@") else None
            try:
                game_value = float(game.get("value"))
            except (TypeError, ValueError):
                game_value = None
            if venue and game_value is not None:
                venue_values[venue].append(game_value)
        target_venue = "home" if own_abbr == home else "away" if own_abbr == away else None
        venue_split = {
            "target_venue": target_venue,
            "home_average": round(statistics.mean(venue_values["home"]), 2) if venue_values["home"] else None,
            "home_games": len(venue_values["home"]),
            "away_average": round(statistics.mean(venue_values["away"]), 2) if venue_values["away"] else None,
            "away_games": len(venue_values["away"]),
            "target_venue_average": (
                round(statistics.mean(venue_values[target_venue]), 2)
                if target_venue and len(venue_values[target_venue]) >= 3 else None
            ),
        }
        context: dict[str, Any] = {
            "version": 2,
            "available": False, "position": position, "opponent": opponent,
            "recent_form": recent_form, "venue_split": venue_split,
            "schedule_context": {
                "player": _rest_summary(player_days, game_day),
                "team": _rest_summary(own_team_days, game_day),
                "opponent": _rest_summary(opponent_team_days, game_day),
                "home_away": "home" if own_abbr == home else "away" if own_abbr == away else None,
            },
            "position_sample_games": 0, "position_allowed": None,
            "league_position_average": None, "position_defense_delta_pct": None,
            "likely_defenders": [], "direct_matchup": None, "direct_matchups": [],
            "injury_adjustment": None, "pace_adjustment_pct": None,
            "adjusted_reference": None, "confidence": "unavailable",
            "note": "Brak wystarczających danych do oceny matchup.",
        }
        if opponent_id and position:
            group = _group(position)
            market = str(offer.get("market") or "")
            market_key = f"{position}:{market}"
            team_values = allowed.get(opponent_id, {}).get(market_key, [])
            league_values = league_position.get(position, {}).get(market, [])
            sample = allowed_counts.get(opponent_id, {}).get(position, 0)
            if sample >= 5 and len(team_values) >= 5 and len(league_values) >= 5:
                defense_avg = statistics.mean(team_values)
                league_avg = statistics.mean(league_values)
                delta = (defense_avg / league_avg - 1.0) if league_avg else None
                context.update({
                    "available": True, "position_sample_games": sample,
                    "position_allowed": round(defense_avg, 2),
                    "league_position_average": round(league_avg, 2),
                    "position_defense_delta_pct": round(delta * 100, 1) if delta is not None else None,
                    "confidence": "moderate" if sample >= 10 else "limited",
                    "note": "Produkcja rywali grających na tej samej pozycji przeciwko tej drużynie; nie jest to indywidualny przydział krycia.",
                })
                positional_count += 1

            candidates = _matchup_rows_for_team(matchup_rows, opponent_id)
            same_role = []
            direct = []
            for row in candidates:
                off_id = str(row.get("off_player_id") or row.get("offplayerid") or "")
                def_id = str(row.get("def_player_id") or row.get("defplayerid") or "")
                off_pos = _row_position(off_id, position_lookup, row.get("off_player_name") or row.get("offplayername"))
                off_name = normalize_name(
                    row.get("off_player_name") or row.get("offplayername")
                )
                off_team_id = str(row.get("off_team_id") or row.get("offteamid") or "")
                # NBA Stats person IDs and ESPN roster IDs are different
                # namespaces. Match the featured player by normalized name,
                # and use the per-game team IDs as the authoritative team link.
                if not def_id:
                    continue
                defender_team = latest_player_team.get(def_id, ("", None))[0]
                defender_name = row.get("def_player_name") or row.get("defplayername")
                defender_roster = (
                    position_lookup.get(def_id)
                    or position_lookup.get(normalize_name(defender_name))
                    or {}
                )
                roster_team_id = abbr_to_id.get(
                    str(defender_roster.get("team_abbreviation") or "").upper()
                )
                known_teams = [
                    team_id for team_id in (defender_team, roster_team_id)
                    if team_id
                ]
                # A known conflicting current team invalidates the historical
                # opponent pairing. Unknown current membership is retained only
                # as descriptive direct history, never as a likely candidate.
                if any(team_id != str(opponent_id or "") for team_id in known_teams):
                    continue
                current_team_verified = bool(known_teams)
                rotation = defender_rotation(def_id, str(opponent_id or ""), game_day)
                if (
                    pname and off_name == pname
                    and own_team_id and off_team_id == str(own_team_id)
                ):
                    direct.append({
                        **row, "_defender_rotation": rotation,
                        "_current_team_verified": current_team_verified,
                    })
                # Candidate defenders must come from OTHER current teammates
                # at the same broad role and have verified current-team
                # membership plus a meaningful recent playing rotation.
                if (
                    pname and off_name != pname
                    and _group(off_pos) == group
                    and own_team_id and off_team_id == str(own_team_id)
                    and current_team_verified
                    and rotation["games"] >= 2
                    and rotation["average_minutes"] is not None
                    and rotation["average_minutes"] >= 10.0
                ):
                    same_role.append({
                        **row, "_defender_rotation": rotation,
                        "_current_team_verified": True,
                    })
            def defender_summary(row: dict[str, Any], label: str) -> dict[str, Any]:
                def_id = str(row.get("def_player_id") or row.get("defplayerid") or "")
                games_played = int(_num(row, "gp") or 0)
                matchup_minutes = _num(row, "matchup_min")
                rotation = row.get("_defender_rotation") or defender_rotation(def_id, str(opponent_id or ""), game_day)
                def per_game(field: str) -> float | None:
                    total = _num(row, field)
                    return round(total / games_played, 2) if total is not None and games_played > 0 else None
                return {
                    "player_id": def_id,
                    "player": row.get("def_player_name") or row.get("defplayername") or "Unknown defender",
                    "position": _row_position(def_id, position_lookup, row.get("def_player_name") or row.get("defplayername")),
                    "matchup_games": games_played,
                    "matchup_minutes": round(matchup_minutes, 1) if matchup_minutes is not None else None,
                    "defender_recent_games_l10": rotation.get("games"),
                    "defender_average_minutes_l10": rotation.get("average_minutes"),
                    "current_team_verified": bool(row.get("_current_team_verified")),
                    "matchup_points": round(_num(row, "player_pts"), 1) if _num(row, "player_pts") is not None else None,
                    "matchup_points_per_game": per_game("player_pts"),
                    "matchup_assists_per_game": per_game("matchup_ast"),
                    "matchup_turnovers_per_game": per_game("matchup_tov"),
                    "matchup_blocks_per_game": per_game("matchup_blk"),
                    "matchup_threes_per_game": per_game("matchup_fg3m"),
                    "matchup_fg_pct": round((_num(row, "matchup_fg_pct") or 0) * 100, 1) if _num(row, "matchup_fg_pct") is not None else None,
                    "last_game_date": row.get("last_game_date"),
                    "basis": label,
                }
            if direct:
                # A historically frequent but stale assignment should not
                # outrank a defender seen much more recently in this season.
                direct.sort(
                    key=lambda r: (
                        str(r.get("last_game_date") or ""),
                        _num(r, "matchup_min") or 0,
                    ),
                    reverse=True,
                )
                context["direct_matchups"] = [
                    defender_summary(row, "direct historical matchup")
                    for row in direct[:3]
                ]
                context["direct_matchup"] = context["direct_matchups"][0]
                context["available"] = True
                context["confidence"] = "historical_direct"
                context["note"] = "Bezpośredni historyczny matchup z danych NBA Stats; nie jest gwarancją przypisania w nadchodzącym meczu."
                direct_count += 1
            same_role_players = set()
            for row in same_role:
                identity = (
                    str(row.get("off_player_id") or row.get("offplayerid") or "")
                    or normalize_name(row.get("off_player_name") or row.get("offplayername"))
                )
                if identity:
                    same_role_players.add(identity)
            same_role_minutes = sum(_num(row, "matchup_min") or 0 for row in same_role)
            if same_role:
                same_role_history_count += 1
            max_same_role_players = max(max_same_role_players, len(same_role_players))
            max_same_role_minutes = max(max_same_role_minutes, same_role_minutes)
            if (
                len(same_role_players) >= MIN_LIKELY_DEFENDER_TEAMMATES
                and same_role_minutes >= MIN_LIKELY_DEFENDER_MATCHUP_MINUTES
            ):
                same_role_threshold_count += 1
                direct_ids = {
                    str(row.get("def_player_id") or row.get("defplayerid") or "")
                    for row in direct
                }
                by_defender: dict[str, dict[str, Any]] = {}
                for row in same_role:
                    def_id = str(row.get("def_player_id") or row.get("defplayerid") or "")
                    if not def_id or def_id in direct_ids:
                        continue
                    entry = by_defender.setdefault(def_id, {
                        "id": def_id, "row": row, "minutes": 0.0,
                        "last_game_date": "", "players": set(),
                    })
                    entry["minutes"] += _num(row, "matchup_min") or 0
                    teammate_identity = (
                        str(row.get("off_player_id") or row.get("offplayerid") or "")
                        or normalize_name(row.get("off_player_name") or row.get("offplayername"))
                    )
                    if teammate_identity:
                        entry["players"].add(teammate_identity)
                    row_date = str(row.get("last_game_date") or "")
                    if row_date > entry["last_game_date"]:
                        entry["last_game_date"] = row_date
                ranked = sorted(
                    by_defender.values(),
                    key=lambda x: (x["minutes"], x["last_game_date"]),
                    reverse=True,
                )[:3]
                context["likely_defenders"] = []
                for candidate in ranked:
                    summary = defender_summary(
                        {
                            **candidate["row"],
                            "matchup_min": candidate["minutes"],
                            "last_game_date": candidate["last_game_date"] or None,
                        },
                        "historical positional matchup usage",
                    )
                    summary["players_guarded"] = len(candidate["players"])
                    # These minutes combine several teammates, not the
                    # featured player's personal matchup statistics.
                    summary["matchup_points"] = None
                    summary["matchup_games"] = None
                    summary["matchup_points_per_game"] = None
                    summary["matchup_assists_per_game"] = None
                    summary["matchup_turnovers_per_game"] = None
                    summary["matchup_blocks_per_game"] = None
                    summary["matchup_threes_per_game"] = None
                    summary["matchup_fg_pct"] = None
                    context["likely_defenders"].append(summary)
                if context["likely_defenders"]:
                    context["available"] = True
                    context["confidence"] = (
                        "historical_direct_plus_candidates" if direct
                        else "limited_historical_candidates"
                    )
                    context["note"] = (
                        "Bezpośrednia historia krycia oraz kandydaci z matchupów obecnych teammate'ów "
                        "na podobnej roli; kandydaci nie są potwierdzonym przydziałem na kolejny mecz."
                    )
                    likely_count += 1

        # Current confirmed absences are linked only to the same team and to a
        # historical OUT-vs-active split for this exact player/market.
        splits = (player_analysis.get(str(offer.get("analysis_key") or "")) or {}).get("teammate_splits") or []
        team_injury_rows = injury_by_team.get(own_abbr or "", [])
        context["team_injuries"] = [
            {
                "player": x.get("player"), "status": x.get("status"),
                "details": x.get("details"), "date": x.get("date"),
                "confirmed_out": is_confirmed_out_status(x.get("status")),
                "is_target": normalize_name(x.get("player")) == pname,
            }
            for x in team_injury_rows
        ]
        target_report = next(
            (x for x in team_injury_rows if normalize_name(x.get("player")) == pname),
            None,
        )
        if target_report:
            context["target_injury"] = {
                "status": target_report.get("status"),
                "details": target_report.get("details"),
                "confirmed_out": is_confirmed_out_status(target_report.get("status")),
            }
        out_injuries = [
            x for x in team_injury_rows
            if str(x.get("status") or "").strip().casefold() in {"out", "out for season", "inactive"}
        ]
        adjustments = []
        for injury in out_injuries:
            injury_id = str(injury.get("player_id") or "")
            injury_name = normalize_name(injury.get("player"))
            split = next((s for s in splits if (
                (injury_id and str(s.get("teammate_id") or "") == injury_id)
                or normalize_name(s.get("teammate")) == injury_name
            )), None)
            if not split:
                continue
            n_out = int(split.get("out_games") or 0)
            n_active = int(split.get("active_games") or 0)
            if n_out < 2 or n_active < 2:
                continue
            raw_delta = _number(split, "delta_average")
            if raw_delta is None:
                continue
            # Shrink toward zero using the smaller side of the OUT/ACTIVE sample.
            split_sample = min(n_out, n_active)
            shrunk_delta = raw_delta * split_sample / (split_sample + 5.0)
            adjustments.append({
                "teammate": injury.get("player"), "status": injury.get("status"),
                "out_games": n_out, "active_games": n_active,
                "raw_delta": round(raw_delta, 2),
                "shrunk_delta": round(shrunk_delta, 2),
                "minutes_with_active": _number(split, "minutes_with_active"),
                "minutes_with_out": _number(split, "minutes_with_out"),
                "per_minute_delta_pct": _number(split, "per_minute_delta_pct"),
                "confidence": "limited" if min(n_out, n_active) < 5 else "moderate",
                "source": "ESPN current injury report + SportsDataverse historical official injury reports",
            })
        injury_delta = sum(x["shrunk_delta"] for x in adjustments)
        if adjustments:
            context["injury_adjustment"] = {
                "players": adjustments, "per_game_delta": round(injury_delta, 2),
                "sample_quality": "limited" if any(x["confidence"] == "limited" for x in adjustments) else "moderate",
            }
            injury_count += 1

        # A reference estimate is NOT a calibrated probability. It starts from
        # the player's L10 average and applies heavily shrunk context factors.
        form = offer.get("form") or offer
        baseline = _number(offer, "average_l10")
        if baseline is None:
            baseline = _number(form, "average_l10")
        adjusted = baseline
        factors = []
        team_context = offer.get("matchup_context") or {}
        home_pace = _number(team_context, "home_pace")
        away_pace = _number(team_context, "away_pace")
        league_pace = _number(team_context, "league_pace")
        if adjusted is not None and home_pace is not None and away_pace is not None and league_pace and league_pace > 0:
            raw_pace_pct = ((home_pace + away_pace) / 2.0 / league_pace - 1.0) * 100.0
            pace_sample = int(team_context.get("sample_games") or 0)
            pace_weight = pace_sample / (pace_sample + 12.0)
            applied_pace_pct = max(-4.0, min(4.0, raw_pace_pct * pace_weight))
            adjusted *= 1 + applied_pace_pct / 100.0
            context["pace_adjustment_pct"] = round(applied_pace_pct, 1)
            factors.append({"type": "game_pace", "applied_pct": round(applied_pace_pct, 1)})
        delta_pct = context.get("position_defense_delta_pct")
        if adjusted is not None and delta_pct is not None:
            sample = context.get("position_sample_games") or 0
            weight = sample / (sample + 12.0)
            applied_pct = max(-8.0, min(8.0, float(delta_pct) * weight))
            adjusted *= 1 + applied_pct / 100.0
            factors.append({"type": "position_defense", "applied_pct": round(applied_pct, 1)})
        if adjusted is not None and context.get("injury_adjustment"):
            injury_delta = context["injury_adjustment"]["per_game_delta"]
            adjusted += max(-baseline * 0.15, min(baseline * 0.15, injury_delta)) if baseline and baseline > 0 else injury_delta
            factors.append({"type": "confirmed_teammate_absences", "applied_delta": round(injury_delta, 2)})
        if adjusted is not None:
            context["adjusted_reference"] = round(adjusted, 2)
            context["baseline_l10"] = round(baseline, 2) if baseline is not None else None
            context["reference_factors"] = factors
            line = _number(offer, "line")
            difference = adjusted - line if line is not None else None
            context["difference_vs_line"] = round(difference, 2) if difference is not None else None
            context["reference_side"] = "Over" if difference is not None and difference > 0 else "Under" if difference is not None and difference < 0 else "Neutral" if difference == 0 else None
            context["difference_vs_line_pct"] = round(difference / line * 100, 1) if difference is not None and line else None
            selected_side = str(offer.get("best_side") or "").strip().capitalize()
            context["selected_side"] = selected_side or None
            if selected_side in {"Over", "Under"} and context["reference_side"] in {"Over", "Under"}:
                context["side_alignment"] = "supports" if selected_side == context["reference_side"] else "opposes"
            else:
                context["side_alignment"] = "neutral"
            context["confidence"] = context["confidence"] if context["confidence"] != "unavailable" else ("limited" if factors else "unavailable")
            context["reference_note"] = "Orientacyjna korekta średniej L10, nie skalibrowana prognoza prawdopodobieństwa ani rekomendacja zakładu."
        if (context.get("target_injury", {}).get("confirmed_out")):
            context["adjusted_reference"] = None
            context["difference_vs_line"] = None
            context["reference_side"] = None
            context["difference_vs_line_pct"] = None
            context["side_alignment"] = "neutral"
            context["selected_side"] = None
            context["reference_note"] = "Zawodnik ma potwierdzony status OUT – nie pokazuję referencyjnej wartości dla tej linii."
        item["player_matchup"] = context
        enriched.append(item)

    return enriched, {
        "offers_with_position_matchup": positional_count,
        "offers_with_direct_defender_matchup": direct_count,
        "offers_with_confirmed_injury_split": injury_count,
        "offers_with_likely_defender_candidates": likely_count,
        "offers_with_same_role_history": same_role_history_count,
        "offers_meeting_likely_defender_threshold": same_role_threshold_count,
        "max_same_role_teammates_in_sample": max_same_role_players,
        "max_same_role_matchup_minutes": round(max_same_role_minutes, 1),
        "offers_with_rest_context": rest_count,
        "offers_enriched": len(enriched),
        "nba_stats_matchup_rows": len(matchup_rows),
        "position_defense_method": "historical opponent box-score production per 36 minutes by exact current ESPN roster position, using all NBA team rosters; minimum 5 team games",
        "direct_matchup_method": "NBA Stats BoxScoreMatchupsV3 via SportsDataverse; up to three direct pairings ranked by most recent observation; candidates from current teammates at the same broad role",
        "reference_projection": "L10 mean with conservative capped game-pace, exact-position defense and confirmed-out teammate split adjustments; not calibrated",
    }
