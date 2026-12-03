from app.player_matchups import (
    _parse_result_sets,
    _build_position_allowed,
    enrich_player_matchups,
)


def _row(game, team_id, player_id, name, pts, date, abbreviation):
    return {
        "game_id": game, "game_date": date, "team_id": str(team_id),
        "team_abbreviation": abbreviation, "team_name": abbreviation,
        "player_id": str(player_id), "player_name": name, "min": "30",
        "pts": str(pts), "reb": "5", "ast": "4", "fg3m": "2",
        "stl": "1", "blk": "1", "tov": "2",
    }


def test_parse_result_sets_normalizes_official_nba_matchup_rows():
    payload = {
        "resultSets": [{
            "name": "SeasonMatchups",
            "headers": ["OFF_PLAYER_ID", "DEF_PLAYER_ID", "MATCHUP_MIN"],
            "rowSet": [[10, 20, "12:30"]],
        }]
    }
    assert _parse_result_sets(payload) == [{
        "OFF_PLAYER_ID": 10, "DEF_PLAYER_ID": 20, "MATCHUP_MIN": "12:30"
    }]


def test_position_allowed_uses_opponent_boxscore_by_game_and_position():
    logs = []
    for i in range(5):
        day = f"2026-11-{i + 1:02d}"
        logs.append(_row(f"g{i}", 1, 20, "Defender", 100, day, "BOS"))
        logs.append(_row(f"g{i}", 2, 10, "Target", 20 + i, day, "NYK"))
    positions = {
        "10": {"position": "PG"},
        "20": {"position": "SG"},
    }
    allowed, counts = _build_position_allowed(logs, positions)
    assert counts["1"]["PG"] == 5
    assert allowed["1"]["PG:player_points"] == [24, 25.2, 26.4, 27.6, 28.8]


def test_enrichment_attaches_direct_defender_and_shrunk_confirmed_injury_impact():
    logs = []
    for i in range(5):
        day = f"2026-11-{i + 1:02d}"
        logs.extend([
            _row(f"g{i}", 1, 20, "Opponent Defender", 100, day, "BOS"),
            _row(f"g{i}", 2, 10, "Target Guard", 20, day, "NYK"),
            _row(f"g{i}", 2, 30, "Absent Teammate", 10, day, "NYK"),
        ])
    # ESPN roster IDs differ from NBA person IDs; normalized names provide the crosswalk.
    positions = {
        "targetguard": {"position": "PG"},
        "opponentdefender": {"position": "SG"},
        "absentteammate": {"position": "SF"},
    }
    offer = {
        "player_id": "10", "player": "Target Guard", "market": "player_points",
        "line": 22.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "analysis_key": "10:player_points", "best_side": "over",
        "form": {"average_l10": 20, "recent_values": [20] * 10},
    }
    matchup_rows = [{
        "def_team_id": "1", "off_team_id": "2",
        "off_player_id": "2544", "off_player_name": "Target Guard",
        "def_player_id": "20", "def_player_name": "Opponent Defender",
        "gp": "3", "matchup_min": "14.5", "player_pts": "8", "matchup_fg_pct": 0.35,
        "matchup_fg3m": "1", "matchup_ast": "2", "matchup_tov": "1",
    }]
    injuries = [{
        "player_id": "30", "player": "Absent Teammate", "team": "New York Knicks",
        "status": "Out",
    }]
    analysis = {
        "10:player_points": {
            "teammate_splits": [{
                "teammate_id": "30", "teammate": "Absent Teammate",
                "out_games": 4, "active_games": 5, "delta_average": 3.0,
            }]
        }
    }
    enriched, summary = enrich_player_matchups(
        [offer], logs, positions, matchup_rows, injuries, analysis
    )
    context = enriched[0]["player_matchup"]
    assert context["direct_matchup"]["player"] == "Opponent Defender"
    assert context["direct_matchup"]["matchup_games"] == 3
    assert context["injury_adjustment"]["per_game_delta"] == 1.33
    assert context["adjusted_reference"] == 21.33
    assert context["reference_side"] == "Under"
    assert context["difference_vs_line"] == -1.17
    assert context["side_alignment"] == "opposes"
    assert summary["offers_with_direct_defender_matchup"] == 1
    assert summary["offers_with_confirmed_injury_split"] == 1


def test_unknown_or_non_out_injury_does_not_change_reference():
    logs = []
    for i in range(5):
        day = f"2026-11-{i + 1:02d}"
        logs.extend([
            _row(f"g{i}", 1, 20, "Defender", 100, day, "BOS"),
            _row(f"g{i}", 2, 10, "Target", 20, day, "NYK"),
        ])
    positions = {"10": {"position": "PG"}, "20": {"position": "SG"}}
    offer = {
        "player_id": "10", "player": "Target", "market": "player_points",
        "line": 19.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "form": {"average_l10": 20},
    }
    enriched, _ = enrich_player_matchups(
        [offer], logs, positions, [],
        injuries=[
            {"player": "Teammate", "team": "New York Knicks", "status": "Questionable"},
            {"player": "Target", "team": "New York Knicks", "status": "Out", "details": "Ankle"},
        ],
    )
    context = enriched[0]["player_matchup"]
    assert context["injury_adjustment"] is None
    assert any(x["status"] == "Questionable" and not x["confirmed_out"] for x in context["team_injuries"])
    assert context["target_injury"]["status"] == "Out"
    assert context["target_injury"]["confirmed_out"] is True
    assert context["adjusted_reference"] is None
    assert "OUT" in context["reference_note"]



def test_likely_defenders_use_current_teammates_and_require_meaningful_sample():
    logs = []
    for i in range(5):
        day = f"2026-11-{i + 1:02d}"
        logs.extend([
            _row(f"g{i}", 1, 20, "Likely Defender", 100, day, "BOS"),
            _row(f"g{i}", 2, 10, "Target", 20, day, "NYK"),
            _row(f"g{i}", 2, 11, "Guard Two", 12, day, "NYK"),
            _row(f"g{i}", 2, 12, "Guard Three", 10, day, "NYK"),
            _row(f"g{i}", 2, 13, "Guard Four", 8, day, "NYK"),
            _row(f"g{i}", 3, 99, "Other Team Guard", 15, day, "CHI"),
        ])
    positions = {
        "10": {"position": "PG"}, "11": {"position": "SG"},
        "12": {"position": "PG"}, "13": {"position": "SG"},
        "99": {"position": "PG"},
    }
    matchup_rows = [
        {"def_team_id": "1", "off_team_id": "2", "off_player_id": str(pid), "off_player_name": f"Guard {pid}",
         "def_player_id": "20", "def_player_name": "Likely Defender",
         "matchup_min": "15:00", "player_pts": "3"}
        for pid in (11, 12, 13)
    ]
    matchup_rows.append({
        "def_team_id": "1", "off_team_id": "3", "off_player_id": "99", "off_player_name": "Other Team Guard",
        "def_player_id": "21", "def_player_name": "Unrelated Defender",
        "matchup_min": "45:00", "player_pts": "4",
    })
    matchup_rows.append({
        "def_team_id": "1", "off_team_id": "2", "off_player_id": "2544", "off_player_name": "Target",
        "def_player_id": "22", "def_player_name": "Direct Defender",
        "matchup_min": 5, "gp": 1, "player_pts": 2,
    })
    offer = {
        "player_id": "10", "player": "Target", "market": "player_points",
        "line": 20.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "form": {"average_l10": 20},
    }
    enriched, summary = enrich_player_matchups([offer], logs, positions, matchup_rows)
    context = enriched[0]["player_matchup"]
    candidates = context["likely_defenders"]
    assert context["direct_matchup"]["player"] == "Direct Defender"
    assert len(candidates) == 1
    assert candidates[0]["player"] == "Likely Defender"
    assert candidates[0]["matchup_minutes"] == 45
    assert candidates[0]["players_guarded"] == 3
    assert summary["offers_with_same_role_history"] == 1
    assert summary["offers_meeting_likely_defender_threshold"] == 1
    assert summary["offers_with_likely_defender_candidates"] == 1



def test_rest_context_uses_eastern_game_day_and_team_schedule():
    from app.player_matchups import _et_date

    assert _et_date("2026-12-01T02:00:00Z").isoformat() == "2026-11-30"
    logs = [
        _row("previous", 1, 20, "Defender", 100, "2026-11-29", "BOS"),
        _row("previous", 2, 10, "Target", 20, "2026-11-29", "NYK"),
    ]
    offer = {
        "player_id": "10", "player": "Target", "market": "player_points",
        "line": 20.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "commence_time": "2026-12-01T02:00:00Z",
        "form": {"average_l10": 20},
    }
    enriched, _ = enrich_player_matchups(
        [offer], logs, {"10": {"position": "PG"}, "20": {"position": "SG"}}, []
    )
    rest = enriched[0]["player_matchup"]["schedule_context"]
    assert rest["player"]["rest_days"] == 0
    assert rest["player"]["back_to_back"] is True
    assert rest["team"]["games_last_7_days"] == 1
    assert rest["opponent"]["back_to_back"] is True



def test_aggregate_game_matchups_preserves_real_game_team_and_player_pair():
    from app.player_matchups import _aggregate_game_matchup_rows

    rows = _aggregate_game_matchup_rows([
        {
            "season_type_id": "2", "game_id": "0022600001",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 20,
            "def_first_name": "Opponent", "def_family_name": "Defender",
            "def_team_id": 1610612738, "matchup_minutes_sort": 750,
            "player_points": 8, "matchup_assists": 2, "matchup_turnovers": 1,
            "matchup_blocks": 0, "matchup_field_goals_made": 3,
            "matchup_field_goals_attempted": 7, "matchup_three_pointers_made": 1,
        },
        {
            "season_type_id": "2", "game_id": "0022600002",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 20,
            "def_first_name": "Opponent", "def_family_name": "Defender",
            "def_team_id": 1610612738, "matchup_minutes_sort": 600,
            "player_points": 6, "matchup_assists": 1, "matchup_turnovers": 0,
            "matchup_blocks": 1, "matchup_field_goals_made": 2,
            "matchup_field_goals_attempted": 5, "matchup_three_pointers_made": 0,
        },
        {
            "season_type_id": "2", "game_id": "0022600003",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 30,
            "def_first_name": "Traded", "def_family_name": "Defender",
            "def_team_id": 1610612741, "matchup_minutes_sort": 1800,
            "player_points": 20, "matchup_assists": 4, "matchup_turnovers": 2,
            "matchup_blocks": 0, "matchup_field_goals_made": 8,
            "matchup_field_goals_attempted": 12, "matchup_three_pointers_made": 3,
        },
        {
            "season_type_id": "3", "game_id": "0032600001",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 20,
            "def_first_name": "Opponent", "def_family_name": "Defender",
            "def_team_id": 1610612738, "matchup_minutes_sort": 900,
            "player_points": 10, "matchup_assists": 2, "matchup_turnovers": 0,
            "matchup_blocks": 0, "matchup_field_goals_made": 4,
            "matchup_field_goals_attempted": 6, "matchup_three_pointers_made": 2,
        },
    ])
    assert len(rows) == 2
    bos = next(row for row in rows if row["def_team_id"] == "1610612738")
    assert bos["gp"] == 2
    assert bos["matchup_min"] == 22.5
    assert bos["player_pts"] == 14
    assert bos["matchup_fg_pct"] == 0.4167


def test_fetch_defensive_matchups_uses_fresh_sportsdataverse_game_release(tmp_path, monkeypatch):
    import io
    import pyarrow as pa
    import pyarrow.parquet as pq
    import app.player_matchups as module

    module._CACHE.clear()
    monkeypatch.setattr(module, "DATA_CACHE_DIR", tmp_path)
    monkeypatch.setattr(module, "current_season_end_year", lambda: 2027)
    raw_rows = [
        {
            "season_type_id": "2", "game_id": "0022600001",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 20,
            "def_first_name": "Opponent", "def_family_name": "Defender",
            "def_team_id": 1610612738, "matchup_minutes_sort": 750,
            "player_points": 8, "matchup_assists": 2, "matchup_turnovers": 1,
            "matchup_blocks": 0, "matchup_field_goals_made": 3,
            "matchup_field_goals_attempted": 7, "matchup_three_pointers_made": 1,
        },
        {
            "season_type_id": "2", "game_id": "0022600002",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 20,
            "def_first_name": "Opponent", "def_family_name": "Defender",
            "def_team_id": 1610612738, "matchup_minutes_sort": 600,
            "player_points": 6, "matchup_assists": 1, "matchup_turnovers": 0,
            "matchup_blocks": 1, "matchup_field_goals_made": 2,
            "matchup_field_goals_attempted": 5, "matchup_three_pointers_made": 0,
        },
        {
            "season_type_id": "2", "game_id": "0022600003",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 1610612752, "def_person_id": 30,
            "def_first_name": "Traded", "def_family_name": "Defender",
            "def_team_id": 1610612741, "matchup_minutes_sort": 1800,
            "player_points": 20, "matchup_assists": 4, "matchup_turnovers": 2,
            "matchup_blocks": 0, "matchup_field_goals_made": 8,
            "matchup_field_goals_attempted": 12, "matchup_three_pointers_made": 3,
        },
    ]
    buffer = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(raw_rows), buffer)

    class FakeResponse:
        content = buffer.getvalue()

        def raise_for_status(self):
            return None

    calls = []

    def fake_get(url, timeout, follow_redirects, headers):
        calls.append((url, timeout, follow_redirects))
        return FakeResponse()

    monkeypatch.setattr(module.httpx, "get", fake_get)
    logs = [
        _row("0022600001", 1610612738, 20, "Opponent Defender", 100, "2026-11-20", "BOS"),
        _row("0022600001", 1610612752, 10, "Target Guard", 20, "2026-11-20", "NYK"),
        _row("0022600002", 1610612738, 20, "Opponent Defender", 100, "2026-11-21", "BOS"),
        _row("0022600002", 1610612752, 10, "Target Guard", 20, "2026-11-21", "NYK"),
        _row("0022600003", 1610612741, 30, "Traded Defender", 10, "2026-11-19", "CHI"),
    ]
    offers = [{
        "player_id": "10", "player": "Target Guard",
        "home_team": "Boston Celtics", "away_team": "New York Knicks",
    }]
    positions = {
        "10": {"team_abbreviation": "NYK", "position": "PG"},
        "opponent defender": {"team_abbreviation": "BOS", "position": "SG"},
    }
    rows, meta = module.fetch_defensive_matchups(offers, logs, positions)
    assert len(calls) == 1
    assert calls[0][0].endswith("game_matchups_2027.parquet")
    assert len(rows) == 1
    assert rows[0]["def_team_id"] == "1610612738"
    assert rows[0]["gp"] == 2
    assert rows[0]["matchup_min"] == 22.5
    assert rows[0]["last_game_date"] == "2026-11-21"
    assert meta["provider"] == "SportsDataverse nba_stats_game_matchups"
    assert meta["teams_fetched"] == 1
    assert meta["mapped_defender_rows"] == 2


def test_board_schema_uses_top_level_l10_average_for_reference():
    logs = [
        _row("g1", 1, 20, "Defender", 100, "2026-11-29", "BOS"),
        _row("g1", 2, 10, "Target", 20, "2026-11-29", "NYK"),
    ]
    offer = {
        "player_id": "10", "player": "Target", "market": "player_points",
        "line": 19.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "average_l10": 20.4, "average_minutes_l10": 32.5,
        "recent_values": [22, 20, 21, 18, 19, 20, 22, 17, 24, 21],
        "recent_games": [
            {"value": 18, "home_away": "home"},
            {"value": 19, "home_away": "home"},
            {"value": 22, "home_away": "away"},
            {"value": 20, "home_away": "away"},
            {"value": 21, "home_away": "away"},
        ],
        "best_side": "over",
    }
    enriched, _ = enrich_player_matchups(
        [offer], logs, {"10": {"position": "PG"}, "20": {"position": "SG"}}, []
    )
    context = enriched[0]["player_matchup"]
    assert context["baseline_l10"] == 20.4
    assert context["adjusted_reference"] == 20.4
    assert context["reference_side"] == "Over"
    assert context["recent_form"]["average_l5"] == 20
    assert context["recent_form"]["delta_l5_vs_l10"] == -0.4
    assert context["recent_form"]["average_minutes_l10"] == 32.5
    assert context["venue_split"]["target_venue"] == "away"
    assert context["venue_split"]["away_average"] == 21
    assert context["venue_split"]["target_venue_average"] == 21



def test_direct_matchups_keep_three_recent_pairings_and_dates():
    logs = [
        _row("g1", 1, 20, "Defender One", 100, "2026-11-20", "BOS"),
        _row("g1", 2, 10, "Target", 20, "2026-11-20", "NYK"),
    ]
    offer = {
        "player_id": "10", "player": "Target", "market": "player_points",
        "line": 20.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "form": {"average_l10": 20},
    }
    rows = [
        {
            "def_team_id": "1", "off_team_id": "2",
            "off_player_id": "2544", "off_player_name": "Target",
            "def_player_id": str(pid), "def_player_name": name,
            "gp": 2, "matchup_min": minutes, "player_pts": 8,
            "last_game_date": day,
        }
        for pid, name, minutes, day in (
            (20, "Defender One", 30, "2026-11-10"),
            (21, "Defender Two", 12, "2026-11-28"),
            (22, "Defender Three", 20, "2026-11-25"),
            (23, "Defender Four", 45, "2026-11-01"),
        )
    ]
    enriched, _ = enrich_player_matchups(
        [offer], logs,
        {"target": {"position": "PG"}, "defender one": {"position": "SG"}},
        rows,
    )
    context = enriched[0]["player_matchup"]
    assert context["direct_matchup"]["player"] == "Defender Two"
    assert [x["player"] for x in context["direct_matchups"]] == [
        "Defender Two", "Defender Three", "Defender One"
    ]
    assert context["direct_matchup"]["last_game_date"] == "2026-11-28"
    assert context["direct_matchup"]["matchup_points_per_game"] == 4


def test_game_matchup_aggregation_preserves_missing_values_and_latest_date():
    from app.player_matchups import _aggregate_game_matchup_rows

    rows = _aggregate_game_matchup_rows([
        {
            "season_type_id": "2", "game_id": "0022600001", "game_date": "2026-11-10",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 2, "def_person_id": 20, "def_first_name": "Opponent",
            "def_family_name": "Defender", "def_team_id": 1,
            "matchup_minutes_sort": 600, "player_points": 8,
            "matchup_assists": 2, "matchup_turnovers": 1, "matchup_blocks": 0,
            "matchup_field_goals_made": 3, "matchup_field_goals_attempted": 7,
            "matchup_three_pointers_made": 1, "matchup_three_pointers_attempted": 3,
        },
        {
            "season_type_id": "2", "game_id": "0022600002", "game_date": "2026-11-28",
            "off_person_id": 10, "off_first_name": "Target", "off_family_name": "Guard",
            "off_team_id": 2, "def_person_id": 20, "def_first_name": "Opponent",
            "def_family_name": "Defender", "def_team_id": 1,
            "matchup_minutes_sort": 300, "player_points": None,
            "matchup_assists": 1, "matchup_turnovers": 0, "matchup_blocks": 0,
            "matchup_field_goals_made": None, "matchup_field_goals_attempted": None,
            "matchup_three_pointers_made": 0, "matchup_three_pointers_attempted": 1,
        },
    ])
    assert len(rows) == 1
    assert rows[0]["last_game_date"] == "2026-11-28"
    assert rows[0]["gp"] == 2
    assert rows[0]["matchup_min"] == 15
    assert rows[0]["player_pts"] is None
    assert rows[0]["matchup_fg_pct"] is None
    assert rows[0]["matchup_ast"] == 3



def test_confirmed_out_status_parser_is_conservative():
    from app.player_matchups import is_confirmed_out_status
    assert is_confirmed_out_status("Out") is True
    assert is_confirmed_out_status("Out For Season") is True
    assert is_confirmed_out_status("Out - Left knee") is True
    assert is_confirmed_out_status("Inactive") is True
    assert is_confirmed_out_status("Questionable") is False
    assert is_confirmed_out_status("Doubtful") is False
    assert is_confirmed_out_status("Day-To-Day") is False


def test_confirmed_out_target_props_are_removed_but_teammate_props_remain():
    from app.player_matchups import filter_confirmed_out_offers
    offers = [
        {"player": "Unavailable Player", "market": "player_points",
         "player_matchup": {"target_injury": {"status": "Out", "confirmed_out": True}}},
        {"player": "Available Teammate", "market": "player_assists",
         "player_matchup": {"team_injuries": [{"player": "Unavailable Player", "status": "Out"}]}},
        {"player": "Questionable Player", "market": "player_rebounds",
         "player_matchup": {"target_injury": {"status": "Questionable", "confirmed_out": False}}},
    ]
    kept, excluded = filter_confirmed_out_offers(offers)
    assert [row["player"] for row in kept] == ["Available Teammate", "Questionable Player"]
    assert [row["player"] for row in excluded] == ["Unavailable Player"]


def test_old_direct_defender_is_not_shown_after_moving_to_another_team():
    logs = []
    for i in range(5):
        day = f"2026-11-{i + 1:02d}"
        logs.extend([
            _row(f"g{i}", 1, 20, "Former Opponent Defender", 100, day, "BOS"),
            _row(f"g{i}", 2, 10, "Target Guard", 20, day, "NYK"),
        ])
    # The defender's latest game is now for a different team.
    logs.append(_row("g5", 3, 20, "Former Opponent Defender", 100, "2026-11-06", "CHI"))
    positions = {
        "targetguard": {"position": "PG"},
        "formeropponentdefender": {"position": "SG"},
    }
    offer = {
        "player_id": "10", "player": "Target Guard", "market": "player_points",
        "line": 20.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "form": {"average_l10": 20},
    }
    rows = [{
        "def_team_id": "1", "off_team_id": "2",
        "off_player_id": "2544", "off_player_name": "Target Guard",
        "def_player_id": "20", "def_player_name": "Former Opponent Defender",
        "gp": 5, "matchup_min": 55, "player_pts": 20,
    }]
    enriched, summary = enrich_player_matchups([offer], logs, positions, rows)
    context = enriched[0]["player_matchup"]
    assert context["direct_matchup"] is None
    assert context["direct_matchups"] == []
    assert summary["offers_with_direct_defender_matchup"] == 0


def test_likely_defender_candidates_require_current_opponent_team_membership():
    logs = []
    for i in range(5):
        day = f"2026-11-{i + 1:02d}"
        logs.extend([
            _row(f"g{i}", 1, 20, "Former Opponent Defender", 100, day, "BOS"),
            _row(f"g{i}", 2, 10, "Target", 20, day, "NYK"),
            _row(f"g{i}", 2, 11, "Guard Two", 12, day, "NYK"),
            _row(f"g{i}", 2, 12, "Guard Three", 10, day, "NYK"),
            _row(f"g{i}", 2, 13, "Guard Four", 8, day, "NYK"),
        ])
    logs.append(_row("g5", 3, 20, "Former Opponent Defender", 100, "2026-11-06", "CHI"))
    positions = {
        "10": {"position": "PG"}, "11": {"position": "SG"},
        "12": {"position": "PG"}, "13": {"position": "SG"},
    }
    rows = [{
        "def_team_id": "1", "off_team_id": "2",
        "off_player_id": str(pid), "off_player_name": name,
        "def_player_id": "20", "def_player_name": "Former Opponent Defender",
        "matchup_min": 20, "last_game_date": "2026-11-05",
    } for pid, name in ((11, "Guard Two"), (12, "Guard Three"), (13, "Guard Four"))]
    offer = {
        "player_id": "10", "player": "Target", "market": "player_points",
        "line": 20.5, "home_team": "Boston Celtics", "away_team": "New York Knicks",
        "form": {"average_l10": 20},
    }
    enriched, _ = enrich_player_matchups([offer], logs, positions, rows)
    assert enriched[0]["player_matchup"]["likely_defenders"] == []
