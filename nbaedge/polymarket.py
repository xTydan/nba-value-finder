"""Polymarket prices of NBA games: winner, spreads, totals, team totals and player props (public API, read only, no key).

A share pays 1 dollar when its outcome happens, so a price is a probability. Only the order book counts: to back an outcome
one pays the best ask, to back the other side 1 - best bid. Takers also pay a fee of rate x price x (1 - price) per share
(sports: rate 0.05, i.e. 1.25 cents at 50 cents). An empty book often shows a "price" of 50 cents that nobody would trade at,
so `judge` looks only at real offers and marks markets without them as unreliable.
"""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timedelta
from typing import Any

import requests

from .common import LOG, USER_AGENT, clean, iso, parse_time, team_code

GAMMA = "https://gamma-api.polymarket.com/events/keyset"
CLOB = "https://clob.polymarket.com"
GAME_SLUG = re.compile(r"^nba-[a-z0-9]+-[a-z0-9]+-(\d{4}-\d{2}-\d{2})$")
MAX_GAP = 1.0                      # log-odds between bid and ask up to which both sides count (38 against 62 cents, 2 against 5)
FAR = 0.10                         # an offer this close to 0 or 1 opposite a real one is only a placeholder
MARGIN = 0.15                      # log-odds between a market maker's offer and his own estimate, see `judge`
MIN_LIQUIDITY = 100.0
ABSENT = "last fair market price"            # from the rules of the player lines
DEFAULT_FEE = 0.05
PROPS = {"points": "pts", "rebounds": "reb", "assists": "ast", "threes": "fg3m", "steals": "stl", "blocks": "blk", "turnovers": "tov",
         "points_rebounds_assists": "pra", "points_rebounds": "pr", "points_assists": "pa", "rebounds_assists": "ra", "steals_blocks": "bs"}
PROP_TITLE = re.compile(r"^(?P<name>.+?):\s*(?P<what>.+?)\s+O/U\s+(?P<line>\d+(?:\.\d+)?)\s*$")


class PolymarketError(RuntimeError):
    pass


def _list(value: Any) -> list[Any]:
    """Gamma sends some lists as JSON text."""
    if isinstance(value, list):
        return value
    try:
        found = json.loads(value) if isinstance(value, str) else []
    except ValueError:
        return []
    return found if isinstance(found, list) else []


def _num(value: Any) -> float | None:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def fee(price: float, rate: float) -> float:
    """Taker fee per share."""
    return rate * price * (1 - price)


# ---------------------------------------------------------------- one market
def parse_market(m: dict[str, Any], home: str, away: str) -> dict[str, Any] | None:
    """A market in our terms, or None when the model has nothing to say about it (quarters, halves, exact margin ...).

    kind   ml | spread | total | team_total | prop
    line   ml: None; spread: home margin that has to be beaten ("yes" = home margin > line); totals and props: the usual line
    flip   True when the market's first outcome is the opposite of "yes" """
    kind, outcomes = m.get("sportsMarketType"), [str(o) for o in _list(m.get("outcomes"))]
    if len(outcomes) != 2 or m.get("closed"):
        return None
    line, out = _num(m.get("line")), dict(stat=None, player=None, team=None, flip=False)
    if kind == "moneyline":
        first, second = (team_code(o) for o in outcomes)
        if {first, second} != {home, away}:
            return None
        out.update(kind="ml", line=None, flip=first == away)
    elif kind == "spreads":
        first = team_code(outcomes[0])
        if first not in (home, away) or line is None or line == int(line):
            return None
        out.update(kind="spread", line=-line if first == home else line, flip=first == away)
    elif kind in ("totals", "team_totals"):
        if line is None or outcomes[0].lower() not in ("over", "yes") or line == int(line):
            return None
        out.update(kind="total", line=line)
        if kind == "team_totals":
            code = team_code(re.split(r"\s+team total", str(m.get("question") or ""), flags=re.I)[0])
            if code not in (home, away):
                return None
            out.update(kind="team_total", team=code)
    elif kind in PROPS:
        t = PROP_TITLE.match(str(m.get("groupItemTitle") or m.get("question") or ""))
        if not t or outcomes[0].lower() not in ("yes", "over"):
            return None
        line = float(t["line"]) if line is None else line
        if line == int(line):
            return None
        # without the player the market is settled at the last fair price, close to a refund; see events()
        out.update(kind="prop", stat=PROPS[kind], player=t["name"].strip(), line=line, refund=ABSENT in str(m.get("description") or "").lower())
    else:
        return None
    bid, ask = _num(m.get("bestBid")), _num(m.get("bestAsk"))
    bid, ask = bid if bid and 0 < bid < 1 else None, ask if ask and 0 < ask < 1 else None
    if not m.get("acceptingOrders", True):                # trading is stopped: the prices are only a memory
        bid = ask = None
    tokens = [str(t) for t in _list(m.get("clobTokenIds"))][:2]
    if out["flip"]:                                       # from here on prices are those of "yes"
        bid, ask = 1 - ask if ask is not None else None, 1 - bid if bid is not None else None
        tokens = tokens[::-1]
    rate = _num((m.get("feeSchedule") or {}).get("rate")) if m.get("feesEnabled", True) else 0.0
    liquidity = _num(m.get("liquidityNum")) or _num(m.get("liquidity")) or 0.0
    out.update(id=str(m.get("id")), bid=clean(bid), ask=clean(ask), liquidity=round(liquidity), volume=round(_num(m.get("volumeNum")) or 0),
               fee=DEFAULT_FEE if rate is None else rate, tokens=tokens if len(tokens) == 2 else None)
    return judge(out)


def _logit(p: float) -> float:
    return math.log(p / (1 - p))


def _expit(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def judge(m: dict[str, Any]) -> dict[str, Any]:
    """What the market thinks (`mid`), which sides have a real offer (`book`: both, yes, no) and whether the book can be
    trusted (`ok`). Used again whenever prices are renewed; web/rules.js does the same.

    In a normal book the middle of both prices is the market's chance. On player lines market makers mostly sell "over"
    alone and the other side holds a placeholder of 1 to 9 cents. Their offer still tells what they think: on 28 December
    2026 the offers on 137 lines followed the model with a correlation of 0.9 and stood 0.15 log-odds (3 to 4 cents)
    higher. So the chance is read that much below the offer, and only the side on offer can become a pick.
    """
    m["mid"] = m["book"] = None
    m["ok"] = False
    bid = m["bid"] if m.get("bid") is not None and 0 < m["bid"] < 1 else None
    ask = m["ask"] if m.get("ask") is not None and 0 < m["ask"] < 1 else None
    if bid is not None and ask is not None and bid >= ask:
        return m
    if bid is not None and ask is not None and _logit(ask) - _logit(bid) <= MAX_GAP + 1e-9:
        m["book"], mid = "both", _expit((_logit(ask) + _logit(bid)) / 2)
    elif ask is not None and ask <= 1 - FAR + 1e-9:
        m["book"], mid = "yes", _expit(_logit(ask) - MARGIN)
    elif bid is not None and bid >= FAR - 1e-9:
        m["book"], mid = "no", _expit(_logit(bid) + MARGIN)
    else:
        return m
    m["mid"], m["ok"] = round(mid, 4), m["liquidity"] >= MIN_LIQUIDITY
    return m


# ---------------------------------------------------------------- events
def parse_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    slug = str(ev.get("slug") or "")
    found = GAME_SLUG.match(slug)
    if not found or ev.get("closed"):
        return None
    teams = {str(t.get("ordering") or t.get("homeAway") or "").lower(): team_code(t.get("name") or t.get("abbreviation")) for t in ev.get("teams") or []}
    names = [team_code(x) for x in re.split(r"\s+(?:vs\.?|@|at)\s+", str(ev.get("title") or ""), flags=re.I)]
    if len(names) != 2 or None in names:
        return None
    home = teams.get("home") if teams.get("home") in names else names[1]           # titles read "away vs. home"
    away = names[0] if home == names[1] else names[1]
    starts = parse_time(ev.get("startTime")) or next((t for t in (parse_time(m.get("gameStartTime")) for m in ev.get("markets") or []) if t), None)
    markets = [x for x in (parse_market(m, home, away) for m in ev.get("markets") or []) if x]
    return dict(id=str(ev.get("id")), slug=slug, url=f"https://polymarket.com/event/{slug}", date_et=found[1], starts=iso(starts), home=home, away=away, markets=markets)


def events(now: datetime, days: int = 3) -> list[dict[str, Any]]:
    """Open NBA games of the next days."""
    params: dict[str, Any] = dict(tag_slug="nba", closed="false", limit=5, start_time_min=iso(now - timedelta(hours=5)), start_time_max=iso(now + timedelta(days=days)))
    out, cursor = [], None
    with requests.Session() as s:
        s.headers["User-Agent"] = USER_AGENT
        for _ in range(60):
            data = _get(s, {**params, **({"after_cursor": cursor} if cursor else {})})
            out += [e for e in (parse_event(ev) for ev in data.get("events") or []) if e]
            cursor = data.get("next_cursor")
            if not cursor:
                props = [m for e in out for m in e["markets"] if m["kind"] == "prop"]
                other = [m for m in props if not m["refund"]]
                (LOG.warning if other else LOG.info)("Polymarket: %s of %s player lines are settled at the last fair price when he does not play%s", len(props) - len(other), len(props),
                                                     f", not {other[0]['player']} {other[0]['stat']}" if other else "")
                return out
    LOG.warning("Polymarket: more pages than expected, the list may be incomplete")
    return out


def _get(s: requests.Session, params: dict[str, Any]) -> dict[str, Any]:
    error: Exception | None = None
    for attempt in range(3):
        try:
            r = s.get(GAMMA, params=params, timeout=60)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict):
                return data
            raise ValueError("unexpected answer")
        except (requests.RequestException, ValueError) as exc:
            error = exc
            time.sleep(2 * (attempt + 1))
    raise PolymarketError(f"Polymarket: {error}")


# ---------------------------------------------------------------- order book depth
def depth(wanted: list[tuple[str, float]]) -> dict[str, float]:
    """Dollars that can be spent on each token up to a price limit: {token: usd}. Missing when the book could not be read."""
    out: dict[str, float] = {}
    for i in range(0, len(wanted), 50):
        part = dict(wanted[i:i + 50])
        try:
            r = requests.post(f"{CLOB}/books", json=[{"token_id": t} for t in part], timeout=30, headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            for b in r.json():
                limit = part.get(str(b.get("asset_id")))
                if limit is not None:
                    levels = [(_num(x.get("price")), _num(x.get("size"))) for x in b.get("asks") or []]
                    out[str(b["asset_id"])] = round(sum(p * n for p, n in levels if p and n and p <= limit + 1e-9), 2)
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            LOG.warning("Order books: %s", exc)
    return out


__all__ = ["events", "parse_event", "parse_market", "judge", "depth", "fee", "PolymarketError", "MAX_GAP", "FAR", "MARGIN", "MIN_LIQUIDITY"]
