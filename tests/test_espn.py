from app import espn


def test_scoreboard_normalizes_event(monkeypatch):
    monkeypatch.setattr(espn, "_get_json", lambda *args, **kwargs: {
        "events": [{
            "id": "123", "name": "Boston Celtics at New York Knicks",
            "shortName": "BOS @ NYK", "date": "2026-11-23T00:00Z",
            "competitions": [{
                "status": {"type": {"description": "Scheduled", "state": "pre"}},
                "venue": {"fullName": "Madison Square Garden"},
                "competitors": [
                    {"homeAway": "away", "team": {"id": "2", "displayName": "Boston Celtics", "abbreviation": "BOS"}},
                    {"homeAway": "home", "team": {"id": "18", "displayName": "New York Knicks", "abbreviation": "NYK"}},
                ],
            }],
        }]
    })
    result = espn.get_scoreboard("20261123")
    assert result["count"] == 1
    assert result["events"][0]["competitors"][0]["abbreviation"] == "BOS"
    assert result["events"][0]["status_state"] == "pre"


def test_injury_team_name_is_always_a_string(monkeypatch):
    monkeypatch.setattr(espn, "_get_json", lambda *args, **kwargs: {
        "teams": [{
            "team": {"id": "1", "name": {"displayName": "Los Angeles Lakers"}},
            "injuries": [{
                "athlete": {"id": "2", "displayName": "Player Name"},
                "status": {"description": "Out"},
            }],
        }]
    })
    result = espn.get_injuries()
    assert result["players"][0]["team"] == "Los Angeles Lakers"
    assert isinstance(result["players"][0]["team"], str)
    assert result["players"][0]["status"] == "Out"


def test_boxscore_parser_normalizes_player_stats_and_dnp():
    event = {"id": "game-1", "date": "2026-11-25T00:00:00Z"}
    payload = {"boxscore": {"players": [{
        "team": {"id": "1", "abbreviation": "BOS"},
        "statistics": [{"names": ["MIN", "FG", "3PT", "FT", "REB", "AST", "TO", "STL", "BLK", "PTS"],
            "athletes": [
                {"athlete": {"id": "123", "displayName": "Player One"},
                 "stats": ["32:10", "8-15", "2-5", "4-4", "7", "6", "2", "1", "0", "22"]},
                {"athlete": {"id": "456", "displayName": "Player Two"},
                 "stats": ["DNP - Coach's Decision"]},
            ]}]
    }]}}
    rows = espn._boxscore_player_rows(payload, event)
    assert rows[0]["game_date"] == "2026-11-24"
    assert rows[0]["pts"] == "22"
    assert rows[0]["fg3m"] == "2"
    assert rows[0]["tov"] == "2"
    assert rows[0]["_source"] == "ESPN box score"
    assert rows[1]["min"] == "0:00"


def test_boxscore_fetch_skips_non_final_events(monkeypatch):
    calls = []
    monkeypatch.setattr(espn, "_get_json", lambda *args, **kwargs: calls.append(args) or {})
    logs, meta = espn.get_boxscore_player_logs([
        {"id": "scheduled", "status_state": "pre", "date": "2026-11-25T00:00:00Z"}
    ])
    assert logs == []
    assert calls == []
    assert meta["finalized_events_checked"] == 0



def test_roster_slug_aliases_keep_canonical_team_abbreviations():
    from app.espn import ESPN_TEAM_SLUGS

    assert ESPN_TEAM_SLUGS["GSW"] == "gs"
    assert ESPN_TEAM_SLUGS["NOP"] == "no"
    assert ESPN_TEAM_SLUGS["NYK"] == "ny"
    assert ESPN_TEAM_SLUGS["SAS"] == "sa"
    assert ESPN_TEAM_SLUGS["UTA"] == "utah"
    assert ESPN_TEAM_SLUGS["WAS"] == "wsh"



def test_team_roster_keeps_team_abbreviation_separate_from_player_position(tmp_path, monkeypatch):
    import app.espn as module

    module._CACHE.clear()
    monkeypatch.setattr(module, "DATA_CACHE_DIR", tmp_path)
    calls = []

    def fake_get_json(url, params=None):
        calls.append(url)
        return {
            "athletes": [{
                "id": "espn-123", "displayName": "Test Guard",
                "position": {"abbreviation": "PG", "displayName": "Point Guard"},
            }]
        }

    monkeypatch.setattr(module, "_get_json", fake_get_json)
    roster = module.get_team_roster_positions("GSW")
    assert calls == [f"{module.BASE}/teams/gs/roster"]
    assert roster["espn-123"]["position"] == "PG"
    assert roster["espn-123"]["team_abbreviation"] == "GSW"
    assert module.get_team_roster_positions("GSW")["espn-123"]["team_abbreviation"] == "GSW"
    assert len(calls) == 1



def test_get_positions_for_teams_fetches_unique_rosters_and_merges_results(monkeypatch):
    import app.espn as module

    calls = []

    def fake_roster(team):
        calls.append(team)
        return {
            f"{team.lower()}-id": {"position": "PG", "team_abbreviation": team},
            f"player-{team.lower()}": {"position": "PG", "team_abbreviation": team},
        }

    monkeypatch.setattr(module, "get_team_roster_positions", fake_roster)
    positions = module.get_positions_for_teams(["NYK", "BOS", "NYK"])
    assert sorted(calls) == ["BOS", "NYK"]
    assert positions["bos-id"]["team_abbreviation"] == "BOS"
    assert positions["nyk-id"]["team_abbreviation"] == "NYK"
