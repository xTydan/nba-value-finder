"""Build the static GitHub Pages snapshot. All provider calls happen in Actions."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import espn, prop_line, sportsdataverse
from app.props_board import build_props_board
from app.matchup_context import build_matchup_context, TEAM_ALIASES
from app.player_matchups import fetch_defensive_matchups, enrich_player_matchups, filter_confirmed_out_offers
from app.matchup_backtest import summarize_matchup_backtest
from app.pick_history import update_pick_history, _team_key
from app.espn import ESPNError
from app.prop_line import PropLineError

SITE = ROOT / "site"


def safe_call(name, fn):
    try:
        return fn(), {"name": name, "available": True, "error": None}
    except (ESPNError, PropLineError, ValueError, RuntimeError) as exc:
        return None, {"name": name, "available": False, "error": str(exc)}


def main():
    SITE.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    odds, odds_status = safe_call("PropLine NBA player props", prop_line.get_player_props)
    injuries, injury_status = safe_call("ESPN injury report", espn.get_injuries)
    historical_data, stats_status = safe_call(
        "SportsDataverse player game logs + historical NBA injury reports",
        sportsdataverse.load_current_season,
    )

    odds_items = (odds or {}).get("items", [])
    player_analysis = {}
    analysis_summary = {"offers_enriched": 0, "offers_unmatched": len(odds_items)}
    stats_meta = None
    positions = {}
    if historical_data:
        logs, historical_injuries, stats_meta = historical_data
        try:
            roster_teams = (
                sorted(set(sportsdataverse.team_abbreviations_for_offers(odds_items, logs)) | set(TEAM_ALIASES))
                if odds_items else []
            )
            positions = espn.get_positions_for_teams(roster_teams) if roster_teams else {}
            odds_items, analysis_summary, player_analysis = sportsdataverse.enrich_player_props(
                odds_items, logs, historical_injuries, positions=positions
            )
            analysis_summary["position_teams_queried"] = len(roster_teams)
            analysis_summary["players_with_positions"] = len({value.get("player_id") for value in positions.values() if value.get("player_id")})
            stats_status["message"] = (
                f"Game logs: {stats_meta['game_log_rows']}; injury-report rows: "
                f"{stats_meta['injury_report_rows']}; schedule rows: {stats_meta.get('schedule_rows', 0)}; "
                f"same-day pregame injury reports: {stats_meta.get('same_day_pregame_injury_reports', 0)}; "
                f"last game in stats feed: "
                f"{stats_meta['last_game_date']}; matched offers: "
                f"{analysis_summary['offers_enriched']}; roster teams: {len(roster_teams)}; "
                f"players with positions: {analysis_summary['players_with_positions']}."
            )
        except Exception as exc:
            stats_status.update({
                "available": False,
                "error": f"Historical analysis failed: {type(exc).__name__}",
            })
            player_analysis = {}
    else:
        stats_status["message"] = "Historical game logs and injury reports are unavailable."
    if stats_meta:
        print("Historical stats metadata:", json.dumps(stats_meta, ensure_ascii=False, sort_keys=True))

    games = []
    game_statuses = []
    # Re-fetch scoreboards for archived PENDING picks: player logs alone are
    # not proof that a game has officially reached Final.
    pending_dates = set()
    history_file = ROOT / "data" / "pick_history.json"
    for archive_path in (history_file, ROOT / "data" / "all_pick_history.json"):
        try:
            archived = json.loads(archive_path.read_text(encoding="utf-8"))
            for _archive_day, day_data in (archived.get("days") or {}).items():
                for pick in day_data.get("picks", []):
                    if pick.get("result") == "PENDING":
                        # Archive keys use Warsaw dates; ESPN scoreboard dates use
                        # the US/Eastern game date stored on each pick.
                        game_day_et = str(pick.get("game_date_et") or "").strip()
                        if game_day_et:
                            pending_dates.add(game_day_et)
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    scoreboard_dates = {(now + timedelta(days=offset)).strftime("%Y%m%d") for offset in (0, 1)}
    scoreboard_dates.update(day.replace("-", "") for day in pending_dates)
    for date in sorted(scoreboard_dates):
        day, status = safe_call(f"ESPN scoreboard {date}", lambda d=date: espn.get_scoreboard(d))
        game_statuses.append(status)
        if day:
            games.extend(day.get("events", []))

    raw_injuries = (injuries or {}).get("players", [])
    impact_injuries = (
        sportsdataverse.filter_impact_injuries(raw_injuries, logs)
        if historical_data else []
    )
    if historical_data:
        injury_status["message"] = (
            f"ESPN: {len(raw_injuries)} zgłoszeń; pokazano {len(impact_injuries)} "
            "starterów i graczy ważnej rotacji według ostatnich minut/występów."
        )
    print("Scoreboard date diagnostics:", json.dumps([{"id": g.get("id"), "name": g.get("name"), "date": g.get("date"), "commence_time": g.get("commence_time")} for g in games[:20]], ensure_ascii=False))
    finalized_games = set()
    from zoneinfo import ZoneInfo
    for game in games:
        if str(game.get("status_state") or "").lower() != "post":
            continue
        competitors = game.get("competitors") or []
        home = next((x.get("name") for x in competitors if x.get("home_away") == "home"), None)
        away = next((x.get("name") for x in competitors if x.get("home_away") == "away"), None)
        game_date = game.get("date")
        if home and away and game_date:
            parsed = datetime.fromisoformat(str(game_date).replace("Z", "+00:00"))
            day_et = parsed.astimezone(ZoneInfo("America/New_York")).date().isoformat()
            finalized_games.add((day_et, _team_key(home), _team_key(away)))
    # ESPN's official box scores are an independent settlement source and
    # must remain usable even when SportsDataverse has not published its CSV yet.
    espn_boxscore_logs, espn_boxscore_meta = espn.get_boxscore_player_logs(games)
    settlement_logs = list(historical_data[0]) if historical_data else []
    settlement_logs.extend(espn_boxscore_logs)

    props_board = build_props_board(odds_items)
    matchup_summary = {"offers_with_matchup_context": 0, "team_game_rows": 0, "teams_with_history": 0, "note": "Historical team context unavailable."}
    player_matchup_summary = {"offers_enriched": 0, "note": "Player matchup data unavailable."}
    nba_matchup_meta = {"provider": "SportsDataverse nba_stats_game_matchups", "source": "NBA Stats BoxScoreMatchupsV3", "available": False, "failures": []}
    matchup_source_status = {
        "name": "SportsDataverse NBA game-level defensive matchups",
        "available": False,
        "error": "Feed not queried; no eligible upcoming player props or historical data.",
    }
    if historical_data:
        try:
            props_board, matchup_summary = build_matchup_context(props_board, historical_data[0])
        except Exception as exc:
            # Team-level context is optional and must never interrupt board/history builds.
            matchup_summary = {"offers_with_matchup_context": 0, "error": type(exc).__name__}
        try:
            nba_matchup_rows, nba_matchup_meta = fetch_defensive_matchups(props_board, historical_data[0], positions)
            props_board, player_matchup_summary = enrich_player_matchups(
                props_board, historical_data[0], positions, nba_matchup_rows,
                injuries=raw_injuries, player_analysis=player_analysis,
            )
            nba_matchup_meta["available"] = bool(nba_matchup_rows)
            matchup_source_status = {
                "name": "SportsDataverse NBA game-level defensive matchups",
                "available": bool(nba_matchup_rows),
                "error": None if nba_matchup_rows else "; ".join(nba_matchup_meta.get("failures") or ["No matchup rows for the current slate."]),
                "message": (
                    f"Season {nba_matchup_meta.get('season')}: {len(nba_matchup_rows)} historical player-vs-player rows; "
                    f"{player_matchup_summary.get('offers_with_direct_defender_matchup', 0)} direct pairings; "
                    f"{player_matchup_summary.get('offers_with_likely_defender_candidates', 0)} likely-defender cards; "
                    f"{player_matchup_summary.get('offers_with_position_matchup', 0)} exact-position samples; "
                    f"{player_matchup_summary.get('offers_with_confirmed_injury_split', 0)} confirmed injury splits."
                ),
            }
        except Exception as exc:
            # The optional game-level matchup release can be temporarily unavailable;
            # retain the board and all other independently sourced context.
            nba_matchup_meta = {
                "provider": "SportsDataverse nba_stats_game_matchups",
                "available": False,
                "failures": [f"{type(exc).__name__}: optional matchup feed unavailable"],
            }
            matchup_source_status = {
                "name": "SportsDataverse NBA game-level defensive matchups",
                "available": False,
                "error": f"{type(exc).__name__}: optional feed unavailable; other analysis continues.",
            }
            try:
                props_board, player_matchup_summary = enrich_player_matchups(
                    props_board, historical_data[0], positions, [],
                    injuries=raw_injuries, player_analysis=player_analysis,
                )
            except Exception:
                player_matchup_summary = {"offers_enriched": 0, "error": "player_context_unavailable"}
    props_board, confirmed_out_exclusions = filter_confirmed_out_offers(props_board)
    player_matchup_summary["confirmed_out_offers_excluded"] = len(confirmed_out_exclusions)
    player_matchup_summary["confirmed_out_players_excluded"] = sorted({
        str(row.get("player") or "") for row in confirmed_out_exclusions if row.get("player")
    })
    if confirmed_out_exclusions:
        injury_status["message"] = (
            str(injury_status.get("message") or "Aktualny raport ESPN.")
            + f" Potwierdzony OUT: wykluczono {len(confirmed_out_exclusions)} ofert "
            + f"({len(player_matchup_summary['confirmed_out_players_excluded'])} zawodników)."
        )
    history_status = update_pick_history(
        props_board, settlement_logs, SITE / "data", now,
        games=games, finalized_games=finalized_games
    )
    try:
        archived_all_picks = json.loads((ROOT / "data" / "all_pick_history.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        archived_all_picks = {"version": 1, "days": {}}
    matchup_backtest = summarize_matchup_backtest(archived_all_picks)
    matchup_backtest_status = {
        "name": "Matchup backtest (pregame archive)",
        "available": True,
        "sample_status": matchup_backtest["sample_status"],
        "error": None,
        "message": (
            f"Settled picks with saved pre-game matchup context: "
            f"{matchup_backtest['counts']['settled_with_pregame_context']}; "
            f"pending context picks: {matchup_backtest['counts']['pending_with_pregame_context']}; "
            f"distinct event/player/market clusters: "
            f"{matchup_backtest['overall']['distinct_event_player_markets']}; "
            f"status: {matchup_backtest['sample_status']}. "
            "Descriptive only; no ranking weights are changed."
        ),
    }
    board_status = "Dane historyczne niedostępne — brak pełnego rankingu L10." if not stats_meta else f"Linie z historią co najmniej 5 meczów: {len(props_board)}."
    print("Matchup context:", json.dumps(matchup_summary, ensure_ascii=False, sort_keys=True))
    print("NBA game-level matchup feed:", json.dumps(nba_matchup_meta, ensure_ascii=False, sort_keys=True))
    print("Player matchup analysis:", json.dumps(player_matchup_summary, ensure_ascii=False, sort_keys=True))
    print("Matchup backtest:", json.dumps(matchup_backtest, ensure_ascii=False, sort_keys=True))

    snapshot = {
        "generated_at": now.isoformat(),
        "refresh_minutes": 60,
        "sources": [odds_status, injury_status, stats_status, *game_statuses, matchup_source_status],
        "player_analysis": player_analysis,
        "analysis_summary": analysis_summary,
        "matchup_summary": matchup_summary,
        "player_matchup_summary": player_matchup_summary,
        "matchup_backtest": matchup_backtest,
        "matchup_backtest_status": matchup_backtest_status,
        "nba_matchup_meta": nba_matchup_meta,
        "stats_meta": stats_meta,
        "espn_boxscore_meta": espn_boxscore_meta,
        "odds_count": (odds or {}).get("count", 0),
        "bookmakers": (odds or {}).get("bookmakers", []),
        "injuries": impact_injuries,
        "confirmed_out_exclusions": confirmed_out_exclusions,
        "games": games,
        "props_board": props_board,
        "pick_history": history_status,
        "board_status": board_status,
        "policy": "No synthetic lines or picks. Missing source data stays unavailable.",
    }
    (SITE / "data").mkdir(exist_ok=True)
    (SITE / "data" / "latest.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    (SITE / "data" / "matchup_backtest.json").write_text(
        json.dumps(matchup_backtest, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    static_src = ROOT / "app" / "static"
    static_dst = SITE / "static"
    if static_dst.exists():
        shutil.rmtree(static_dst)
    shutil.copytree(static_src, static_dst)
    shutil.copy2(static_src / "index.html", SITE / "index.html")
    if stats_meta:
        print(
            f"Historical stats season={stats_meta['season_end_year']} "
            f"last_game_date={stats_meta['last_game_date']} "
            f"game_log_rows={stats_meta['game_log_rows']} "
            f"injury_report_rows={stats_meta['injury_report_rows']}"
        )
        print(
            f"Player analysis: enriched={analysis_summary['offers_enriched']} "
            f"unmatched={analysis_summary['offers_unmatched']} "
            f"player_market_models={analysis_summary['unique_player_market_models']} "
            f"teammate_split_sets={sum(bool(v['teammate_splits']) for v in player_analysis.values())}"
        )
    print(
        "Built static snapshot:",
        f"odds={snapshot['odds_count']}",
        f"injuries={len(snapshot['injuries'])}",
        f"games={len(games)}",
        f"props_board={len(snapshot['props_board'])}",
        f"enriched={analysis_summary['offers_enriched']}",
        f"player_analysis={len(player_analysis)}",
    )
    print("ESPN box score stats:", json.dumps(espn_boxscore_meta, ensure_ascii=False, sort_keys=True))
    print("Pick history:", json.dumps(history_status, ensure_ascii=False, sort_keys=True))
    for status in snapshot["sources"]:
        print(f"{status['name']}: {'OK' if status['available'] else 'UNAVAILABLE'}")
        if status["error"]:
            print(f"  {status['error']}")


if __name__ == "__main__":
    main()
