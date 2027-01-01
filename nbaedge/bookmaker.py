"""The lines of a real bookmaker (DraftKings, published by ESPN) as a second opinion on every bet.

Offers on Polymarket's player lines say little: on 1,138 lines of 28 to 30 December 2026 "over" stood at 52% on average and
won 45%, and next to the model the price added nothing. A bookmaker takes large bets on both sides, so his two prices without
the margin are a real estimate. On 2,211 archived lines model and bookmaker together were better than either alone.

His line is often not the line on Polymarket. `anchor` therefore asks how far the model has to be moved (in log-odds) to
give his chance on his line, and moves the model's chance on the wanted line by the same amount.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests

from .common import LOG, USER_AGENT, clean
from .live import GameForecast

CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/{0}/competitions/{0}/odds"
PROVIDER = "100"                    # DraftKings; 200 are its odds during the game
TWO_WAY = {"Total Points": "pts", "Total Assists": "ast", "Total Rebounds": "reb", "Total 3-Point Field Goals": "fg3m", "Total Steals": "stl", "Total Blocks": "blk",
           "Total Turnovers": "tov", "Total Points and Assists": "pa", "Total Points and Rebounds": "pr", "Total Assists and Rebounds": "ra",
           "Total Points, Rebounds, and Assists": "pra", "Total Steals and Blocks": "bs"}
MILESTONES = {"Points Milestones": "pts", "Assists Milestones": "ast", "Rebounds Milestones": "reb", "3-Point Field Goals Milestones": "fg3m", "Steals Milestones": "stl",
              "Blocks Milestones": "blk", "Points + Assists + Rebounds Milestones": "pra", "Points + Assists Milestones": "pa", "Points + Rebounds Milestones": "pr",
              "Assists + Rebounds Milestones": "ra"}
MARGIN = (0.99, 1.20)               # sum of both prices; outside of it the two do not belong together


def logit(p: float) -> float:
    p = min(0.995, max(0.005, p))
    return math.log(p / (1 - p))


def expit(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def price(odds: Any) -> float | None:
    """What a bet costs per dollar of payout, from American odds: -110 -> 0.524, +150 -> 0.4. ESPN's player lines carry
    several notations at once: {"american": {"value": "-110"}, "decimal": {"value": "1.909"}}."""
    if isinstance(odds, dict):
        found = price((odds.get("american") or {}).get("value"))
        if found is not None:
            return found
        try:
            x = float((odds.get("decimal") or {}).get("value"))
        except (TypeError, ValueError):
            return None
        return 1 / x if x > 1 else None
    text = str(odds if odds is not None else "").strip().upper()
    if text in ("EVEN", "EV"):
        return 0.5
    try:
        x = float(text)
    except ValueError:
        return None
    return -x / (100 - x) if x <= -100 else 100 / (100 + x) if x >= 100 else None


def fair(a: Any, b: Any) -> float | None:
    """Chance of the first side without the bookmaker's margin, which is taken off both sides equally in log-odds."""
    return fair_of(price(a), price(b))


def fair_of(pa: float | None, pb: float | None) -> float | None:
    if pa is None or pb is None or not MARGIN[0] <= pa + pb <= MARGIN[1]:
        return None
    return expit((logit(pa) - logit(pb)) / 2)


# ---------------------------------------------------------------- ESPN's answers
def parse_game(item: dict[str, Any]) -> dict[str, tuple[float | None, float]]:
    """{kind: (line, chance)}: ml (home wins), spread (home margin above the line), total (more points than the line)."""
    out: dict[str, tuple[float | None, float]] = {}
    home, away = item.get("homeTeamOdds") or {}, item.get("awayTeamOdds") or {}
    p = fair(home.get("moneyLine"), away.get("moneyLine"))
    if p is not None:
        out["ml"] = (None, p)
    try:
        spread, total = item.get("spread"), item.get("overUnder")
        p = fair(home.get("spreadOdds"), away.get("spreadOdds"))
        if p is not None and spread is not None:
            out["spread"] = (-float(spread), p)               # -3.5 means that the home team gives 3.5 points
        p = fair(item.get("overOdds"), item.get("underOdds"))
        if p is not None and total:
            out["total"] = (float(total), p)
    except (TypeError, ValueError):
        pass
    return out


def parse_props(items: list[dict[str, Any]]) -> dict[tuple[int, str], tuple[float, float]]:
    """{(player, statistic): (line, chance of more)}. Both sides of a line come one after the other, "over" first; the
    one-sided list of milestones ("6+") repeats the price of "over", so it is used to check the order: where it repeats the
    other price a line is left out, and should ESPN ever list "under" first, all lines are turned round."""
    pairs: dict[tuple[int, str, float], list[Any]] = {}
    steps: dict[tuple[int, str, int], Any] = {}
    for x in items:
        kind = str((x.get("type") or {}).get("name") or "")
        who = re.search(r"/athletes/(\d+)", str((x.get("athlete") or {}).get("$ref")))
        odds = x.get("odds")
        target = ((x.get("current") or {}).get("target") or {})
        if not who or price(odds) is None:
            continue
        try:
            value = float(re.sub(r"[^\d.]", "", str(target.get("value") if target.get("value") is not None else target.get("displayValue"))))
        except ValueError:
            continue
        if kind in TWO_WAY and value != int(value):
            pairs.setdefault((int(who[1]), TWO_WAY[kind], value), []).append(odds)
        elif kind in MILESTONES:
            steps[(int(who[1]), MILESTONES[kind], int(math.ceil(value)))] = odds
    both = {k: (price(x[0]), price(x[1])) for k, x in pairs.items() if len(x) == 2}
    told = {k: price(steps.get((k[0], k[1], int(k[2]) + 1))) for k in both}
    first = {k for k, (a, b) in both.items() if a != b and told[k] == a}
    second = {k for k, (a, b) in both.items() if a != b and told[k] == b}
    turned = len(second) > len(first)
    if turned:
        LOG.warning("DraftKings: 'under' comes first on %s of %s checked lines", len(second), len(first) + len(second))
    out: dict[tuple[int, str], tuple[float, float]] = {}
    for (pid, stat, line), (a, b) in both.items():
        if (pid, stat, line) in (first if turned else second):
            continue
        p = fair_of(b, a) if turned else fair_of(a, b)
        if p is not None and ((pid, stat) not in out or abs(p - 0.5) < abs(out[(pid, stat)][1] - 0.5)):
            out[(pid, stat)] = (line, p)
    return out


def _get(url: str, params: dict[str, Any]) -> dict[str, Any]:
    error: Exception | None = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, timeout=25, headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict):
                return data
            raise ValueError("unexpected answer")
        except (requests.RequestException, ValueError) as exc:
            error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"ESPN odds: {error}")


def lines(gid: int) -> dict[str, Any]:
    """{"game": parse_game(...), "props": parse_props(...)} of one game; empty parts where nothing is offered yet."""
    url = CORE.format(gid)
    try:
        item = next((x for x in _get(url, {"limit": 20}).get("items") or [] if str((x.get("provider") or {}).get("id")) == PROVIDER), None)
        if not item:
            return dict(game={}, props={})
        found: list[dict[str, Any]] = []
        for page in range(1, 6):
            data = _get(f"{url}/{PROVIDER}/propBets", {"limit": 1000, "page": page}) if item.get("propBets") else {}
            found += data.get("items") or []
            if page >= int(data.get("pageCount") or 1):
                break
        return dict(game=parse_game(item), props=parse_props(found))
    except (RuntimeError, KeyError, AttributeError, TypeError, ValueError) as exc:
        LOG.warning("DraftKings, game %s: %s", gid, exc)
        return dict(game={}, props={}, failed=True)


def all_lines(gids: list[int]) -> dict[int, dict[str, Any]]:
    with ThreadPoolExecutor(4) as pool:
        return dict(zip(gids, pool.map(lines, gids)))


# ---------------------------------------------------------------- his opinion on our markets
def moved(at_his: float, his: float, at_ours: float) -> float:
    """The model's chance on our line, moved as far as it takes to agree with the bookmaker on his line."""
    return expit(logit(at_ours) + logit(his) - logit(at_his))


def decided(chance: Callable[[float], float], line: float) -> float:
    """The model's chance on his line. On a whole line a level result is void, so only the decided ones count."""
    if line != int(line):
        return chance(line)
    more, less = chance(line + 0.5), 1 - chance(line - 0.5)
    return more / (more + less) if more + less > 0 else 0.5


def anchor(g: GameForecast, dk: dict[str, Any] | None) -> Callable[[dict[str, Any]], float | None]:
    """A function that tells the bookmaker's chance of "yes" for a market of this game, None when he says nothing about it."""
    game, props = (dk or {}).get("game") or {}, (dk or {}).get("props") or {}
    more = lambda p, stat, line: p.at_least(stat, math.floor(line) + 1)  # noqa: E731

    def of(m: dict[str, Any]) -> float | None:
        kind, line = m["kind"], m.get("line")
        if kind == "prop":
            p, his = g.players.get(m.get("pid") or 0), props.get((m.get("pid") or 0, m["stat"]))
            # both are about a player who takes the court: without him the bookmaker gives the stake back and Polymarket the last fair price
            return clean(moved(more(p, m["stat"], his[0]), his[1], more(p, m["stat"], line))) if p and his else None
        if kind == "ml" and "ml" in game:
            return clean(game["ml"][1])
        if kind == "spread" and "spread" in game:
            return clean(moved(decided(g.home_covers, game["spread"][0]), game["spread"][1], g.home_covers(line)))
        if kind == "total" and "total" in game:
            return clean(moved(decided(g.over, game["total"][0]), game["total"][1], g.over(line)))
        return None
    return of


__all__ = ["all_lines", "lines", "anchor", "moved", "parse_game", "parse_props", "price", "fair"]
