"""Walk-forward descriptive validation for archived pre-game matchup context.

This module evaluates only the matchup snapshots saved with picks before tipoff.
It never rebuilds historical context from today's rosters or injury reports.
"""
from __future__ import annotations

import math
from typing import Any


MIN_CLUSTER_SAMPLE = 30


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n <= 0:
        return None
    rate = wins / n
    z2 = z * z
    denominator = 1.0 + z2 / n
    centre = (rate + z2 / (2.0 * n)) / denominator
    margin = z * math.sqrt((rate * (1.0 - rate) / n) + z2 / (4.0 * n * n)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def _cluster_key(pick: dict[str, Any]) -> str | None:
    """Return a cluster only when all identity fields are present."""
    values = [str(pick.get(key) or "").strip() for key in ("event_id", "player_id", "market")]
    if not all(values):
        return None
    return "|".join(values)


def _group_summary(picks: list[dict[str, Any]]) -> dict[str, Any]:
    wins = sum(1 for pick in picks if pick.get("result") == "WIN")
    losses = sum(1 for pick in picks if pick.get("result") == "LOSS")
    n = wins + losses
    profit = 0.0
    odds_values = []
    clusters = set()
    for pick in picks:
        odds = _number(pick.get("odds"))
        if odds is None or odds <= 1.0:
            continue
        odds_values.append(odds)
        profit += odds - 1.0 if pick.get("result") == "WIN" else -1.0
        cluster = _cluster_key(pick)
        if cluster is not None:
            clusters.add(cluster)
    interval = _wilson_interval(wins, n)
    return {
        "picks": n,
        "wins": wins,
        "losses": losses,
        "hit_rate": round(wins / n, 4) if n else None,
        "hit_rate_ci95": [round(interval[0], 4), round(interval[1], 4)] if interval else None,
        "unit_roi": round(profit / len(odds_values), 4) if odds_values else None,
        "average_odds": round(sum(odds_values) / len(odds_values), 4) if odds_values else None,
        "distinct_event_player_markets": len(clusters),
        "sample_status": "descriptive_only" if len(clusters) >= MIN_CLUSTER_SAMPLE else "insufficient_sample",
    }


def _supports_side(value: Any, side: str, positive_supports_over: bool = True) -> bool | None:
    number = _number(value)
    normalized_side = str(side or "").strip().upper()
    if number is None or normalized_side not in {"OVER", "UNDER"} or number == 0:
        return None
    supports_over = number > 0 if positive_supports_over else number < 0
    return supports_over if normalized_side == "OVER" else not supports_over


def summarize_matchup_backtest(history: dict[str, Any] | None) -> dict[str, Any]:
    """Summarize settled results against their immutable pre-game context snapshots."""
    history = history if isinstance(history, dict) else {}
    seen: set[str] = set()
    all_picks: list[dict[str, Any]] = []
    for day, day_data in (history.get("days") or {}).items():
        if not isinstance(day_data, dict):
            continue
        for pick in day_data.get("picks") or []:
            if not isinstance(pick, dict):
                continue
            identity = str(pick.get("pick_id") or "|".join(
                str(pick.get(key) or "") for key in
                ("event_id", "player_id", "market", "line", "side")
            ))
            if identity in seen:
                continue
            seen.add(identity)
            all_picks.append(pick)

    settled = [p for p in all_picks if p.get("result") in {"WIN", "LOSS"}]
    settled_with_context = [p for p in settled if isinstance(p.get("player_matchup"), dict)]
    settled_without_context = [p for p in settled if not isinstance(p.get("player_matchup"), dict)]
    pending_with_context = [
        p for p in all_picks
        if p.get("result") == "PENDING" and isinstance(p.get("player_matchup"), dict)
    ]

    groups: dict[str, list[dict[str, Any]]] = {
        "direct_matchup": [],
        "no_direct_matchup": [],
        "position_defense_supports": [],
        "position_defense_opposes": [],
        "pace_supports": [],
        "pace_opposes": [],
        "confirmed_injury_adjustment": [],
        "no_confirmed_injury_adjustment": [],
        "back_to_back": [],
        "not_back_to_back": [],
    }
    for pick in settled_with_context:
        context = pick["player_matchup"]
        groups["direct_matchup" if context.get("direct_matchup") else "no_direct_matchup"].append(pick)

        context_version = int(pick.get("matchup_context_version") or context.get("version") or 1)
        if context_version >= 2:
            position_signal = _supports_side(
                context.get("position_defense_delta_pct"), pick.get("side"), positive_supports_over=True
            )
            if position_signal is True:
                groups["position_defense_supports"].append(pick)
            elif position_signal is False:
                groups["position_defense_opposes"].append(pick)

        pace_signal = _supports_side(
            context.get("pace_adjustment_pct"), pick.get("side"), positive_supports_over=True
        )
        if pace_signal is True:
            groups["pace_supports"].append(pick)
        elif pace_signal is False:
            groups["pace_opposes"].append(pick)

        if context.get("injury_adjustment"):
            groups["confirmed_injury_adjustment"].append(pick)
        else:
            groups["no_confirmed_injury_adjustment"].append(pick)

        b2b = (context.get("schedule_context") or {}).get("player", {}).get("back_to_back")
        if b2b is True:
            groups["back_to_back"].append(pick)
        elif b2b is False:
            groups["not_back_to_back"].append(pick)

    overall = _group_summary(settled_with_context)
    return {
        "version": 1,
        "method": "immutable pre-game player_matchup snapshots joined to final WIN/LOSS archive results",
        "minimum_distinct_event_player_markets": MIN_CLUSTER_SAMPLE,
        "sample_status": (
            "insufficient_sample"
            if overall["distinct_event_player_markets"] < MIN_CLUSTER_SAMPLE
            else "descriptive_only"
        ),
        "counts": {
            "archived_picks": len(all_picks),
            "settled_win_loss": len(settled),
            "settled_with_pregame_context": len(settled_with_context),
            "settled_without_pregame_context": len(settled_without_context),
            "pending_with_pregame_context": len(pending_with_context),
        },
        "overall": overall,
        "context_versions": {
            str(version): sum(
                1 for pick in settled_with_context
                if int(pick.get("matchup_context_version") or (pick.get("player_matchup") or {}).get("version") or 1) == version
            )
            for version in sorted({
                int(pick.get("matchup_context_version") or (pick.get("player_matchup") or {}).get("version") or 1)
                for pick in settled_with_context
            })
        },
        "groups": {name: _group_summary(rows) for name, rows in groups.items()},
        "limitations": [
            "This is descriptive validation, not proof that a matchup factor causes a result.",
            "Multiple picks from one event/player/market may be correlated; distinct clusters are reported separately.",
            "Brier score and log loss are unavailable because archived picks do not store calibrated probabilities.",
            "Closing-line value is unavailable because the archive stores captured odds, not a later closing price.",
            "No TOP PICK ranking or reference-projection weights are changed by this report.",
        ],
    }
