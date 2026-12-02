from app.matchup_backtest import summarize_matchup_backtest, _wilson_interval


def _pick(pick_id, result, side="OVER", context=None, odds=2.0):
    if isinstance(context, dict):
        context = {**context, "version": 2}
    return {
        "pick_id": pick_id,
        "event_id": "game-" + pick_id,
        "player_id": "player-" + pick_id,
        "market": "player_points",
        "side": side,
        "odds": odds,
        "result": result,
        "matchup_context_version": 2 if isinstance(context, dict) else None,
        "player_matchup": context,
    }


def test_wilson_interval_is_bounded_and_handles_empty_samples():
    assert _wilson_interval(0, 0) is None
    low, high = _wilson_interval(7, 10)
    assert 0 <= low < 0.7 < high <= 1


def test_matchup_backtest_uses_only_settled_archived_context_and_direction():
    history = {
        "days": {
            "2026-12-01": {
                "picks": [
                    _pick("a", "WIN", "OVER", {
                        "direct_matchup": {"player": "Defender"},
                        "position_defense_delta_pct": 12,
                        "pace_adjustment_pct": 2,
                        "injury_adjustment": {"per_game_delta": 1.2},
                        "schedule_context": {"player": {"back_to_back": True}},
                    }),
                    _pick("b", "LOSS", "UNDER", {
                        "direct_matchup": None,
                        "position_defense_delta_pct": 8,
                        "pace_adjustment_pct": 1,
                        "injury_adjustment": None,
                        "schedule_context": {"player": {"back_to_back": False}},
                    }),
                    _pick("c", "PENDING", "OVER", {
                        "direct_matchup": {"player": "Defender"},
                        "position_defense_delta_pct": 5,
                    }),
                    _pick("d", "WIN", "OVER", None),
                    _pick("e", "PUSH", "OVER", {"direct_matchup": None}),
                ]
            }
        }
    }
    report = summarize_matchup_backtest(history)
    assert report["counts"] == {
        "archived_picks": 5,
        "settled_win_loss": 3,
        "settled_with_pregame_context": 2,
        "settled_without_pregame_context": 1,
        "pending_with_pregame_context": 1,
    }
    assert report["overall"]["picks"] == 2
    assert report["overall"]["hit_rate"] == 0.5
    assert report["overall"]["unit_roi"] == 0.0
    assert report["groups"]["direct_matchup"]["wins"] == 1
    assert report["groups"]["no_direct_matchup"]["losses"] == 1
    assert report["groups"]["position_defense_supports"]["wins"] == 1
    assert report["groups"]["position_defense_opposes"]["losses"] == 1
    assert report["groups"]["pace_supports"]["wins"] == 1
    assert report["groups"]["pace_opposes"]["losses"] == 1
    assert report["groups"]["confirmed_injury_adjustment"]["picks"] == 1
    assert report["groups"]["back_to_back"]["picks"] == 1
    assert report["sample_status"] == "insufficient_sample"


def test_backtest_reports_missing_context_without_fabricating_groups():
    report = summarize_matchup_backtest({
        "days": {"2026-11-25": {"picks": [
            _pick("a", "WIN", context=None),
            _pick("b", "LOSS", context=None),
        ]}}
    })
    assert report["counts"]["settled_with_pregame_context"] == 0
    assert report["counts"]["settled_without_pregame_context"] == 2
    assert report["overall"]["hit_rate"] is None
    assert report["sample_status"] == "insufficient_sample"



def test_legacy_position_defense_snapshot_is_not_mixed_with_v2_rates():
    legacy = _pick("legacy", "WIN", "OVER", {
        "version": 1,
        "position_defense_delta_pct": 40,
        "direct_matchup": None,
    })
    legacy["matchup_context_version"] = 1
    report = summarize_matchup_backtest({"days": {"2026-11-25": {"picks": [legacy]}}})
    assert report["context_versions"] == {"1": 1}
    assert report["groups"]["position_defense_supports"]["picks"] == 0


def test_missing_cluster_identity_does_not_inflate_independent_sample():
    picks = [
        {"result": "WIN", "odds": 2.0, "event_id": "game-1", "player_id": "player-1", "market": "player_points"},
        {"result": "LOSS", "odds": 2.0, "event_id": "game-2", "player_id": None, "market": "player_points"},
        {"result": "WIN", "odds": 2.0, "event_id": "game-3", "player_id": "player-3", "market": ""},
    ]
    from app.matchup_backtest import _group_summary
    summary = _group_summary(picks)
    assert summary["picks"] == 3
    assert summary["distinct_event_player_markets"] == 1
    assert summary["sample_status"] == "insufficient_sample"
