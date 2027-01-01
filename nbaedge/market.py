"""Model against Polymarket: chance of every market, fair chance, value and stake.

Rules (taken over from CS2EDGE, adjusted to what the NBA backtest showed):
* fair chance = model blended with the market on the log-odds scale. On 9,200 games the blend beat both the model and the
  closing line; on 2,200 archived player lines it beat both the model and the bookmaker. When model and market disagree a
  lot, the market often knows something, so a value bet rests on the fair chance, not on the model alone;
* the market is a bookmaker's line without his margin (bookmaker.py), for games together with Polymarket's own middle. The
  offers on Polymarket's player lines alone say next to nothing, so without a bookmaker's line there is no pick;
* a pick needs his confirmation: at the bookmaker's chance alone it must not lose money either;
* the price paid is the best ask plus Polymarket's taker fee;
* a pick needs an edge of 2 points on the fair chance (on the archived lines 2 brought as much per bet as 3) and a value (fair
  chance x odds - 1) of 5%, odds of at most 4.0 and a book that can be trusted. On the first night the prices of picks below 5%
  hardly moved towards them (2% on average, 7% for the others). On player lines usually only "over" is on offer, see polymarket.judge; then only "over" can be a pick;
* stake: a quarter of the Kelly fraction, 1 unit = 1% of the bankroll, between 0.5 and 3 units, but at most 1 unit until
  100 picks have been graded: before that nobody knows whether the edges are real. When the picks of one night
  add up to more than 20 units, all of them are made smaller: they share the model's mistakes, so they are not separate bets.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from .common import LOG, clean, name_key
from .live import GameForecast, PlayerForecast
from .polymarket import fee

MIN_EDGE = 0.02
MIN_EV = 0.05
MAX_ODDS = 4.0
MIN_ODDS = 1.15                    # shorter odds pay too little for the risk of a wrong line-up
MIN_DEPTH = 25.0                   # dollars that must be on offer at an acceptable price
KELLY = 0.25
UNIT = 0.01
STAKE = (0.5, 3.0)
TRIAL = (100, 1.0)                 # until so many picks are graded no stake is higher than this
NIGHT = 20.0                       # units on all picks of one game date
PLAYS_NEEDED = 0.80                # no pick on a player whose participation is in doubt (his "no" is priced on news, not on form)


def logit(p: float) -> float:
    p = min(0.995, max(0.005, p))
    return math.log(p / (1 - p))


def blend(model: float, market: float | None, w: float) -> float | None:
    if market is None or not 0 < market < 1:
        return None
    return 1 / (1 + math.exp(-(w * logit(model) + (1 - w) * logit(market))))


def cost(price: float | None, rate: float) -> float | None:
    """What a share really costs a taker."""
    return price + fee(price, rate) if price is not None and 0 < price < 1 else None


def top_stake(graded: int) -> float:
    return TRIAL[1] if graded < TRIAL[0] else STAKE[1]


def stake(p: float, c: float, top: float = STAKE[1]) -> float:
    """Units: quarter Kelly on the fair chance p at cost c."""
    odds = 1 / c
    full = (p * odds - 1) / (odds - 1)
    return round(min(top, max(STAKE[0], KELLY * full / UNIT)), 1)


def share_out(picks: list[dict[str, Any]]) -> None:
    """Fit the stakes of every game date into NIGHT units."""
    total: dict[str, float] = {}
    for p in picks:
        total[p["date"]] = total.get(p["date"], 0.0) + p["units"]
    for p in picks:
        p["scale"] = round(min(1.0, NIGHT / total[p["date"]]), 4)
        p["units"] = max(0.1, round(p["units"] * p["scale"], 1))


# ---------------------------------------------------------------- chance of a market
def find_player(name: str, players: dict[int, PlayerForecast], roster: dict[str, int]) -> int | None:
    """Player id from Polymarket's spelling; both rosters are searched, first by full name, then by last name and initial."""
    key = name_key(name)
    if key in roster:
        return roster[key]
    parts = name_key(name.split()[0]) if name.split() else "", name_key(" ".join(name.split()[1:]))
    hits = {pid for k, pid in roster.items() if parts[1] and k.endswith(parts[1]) and k[:1] == parts[0][:1]}
    return hits.pop() if len(hits) == 1 else None


def chance(m: dict[str, Any], g: GameForecast) -> float | None:
    """The model's chance of "yes" (home wins, home beats the line, over)."""
    if m["kind"] == "ml":
        return g.home_wins()
    if m["kind"] == "spread":
        return g.home_covers(m["line"])
    if m["kind"] == "total":
        return g.over(m["line"])
    if m["kind"] == "team_total":
        return g.team_over(m["team"], m["line"])
    p = g.players.get(m.get("pid") or 0)
    # only if he plays: without him Polymarket settles both sides at the last fair price, which is close to a refund
    return p.at_least(m["stat"], math.floor(m["line"]) + 1) if p else None


def weight(m: dict[str, Any], w: dict[str, float]) -> float:
    return w["props"] if m["kind"] == "prop" else w["game"] if m["kind"] in ("ml", "spread") else w["total"]


def opinion(m: dict[str, Any]) -> float | None:
    """What the market thinks of "yes": the bookmaker, on games together with a two-sided book of Polymarket."""
    ref = m.get("ref")
    if ref is None:
        return m["mid"]
    return ref if m["kind"] == "prop" or m["book"] != "both" else blend(ref, m["mid"], 0.5)


def value(m: dict[str, Any], w: float) -> None:
    """Fair chance and the value of both sides at the present prices; called again by the page when prices move."""
    m["fair"] = m["best"] = None
    if m.get("model") is None or not m["ok"]:
        return
    m["fair"] = clean(blend(m["model"], opinion(m), w))
    sides = {}
    for side, p, q, price in (("yes", m["fair"], m["model"], m["ask"]), ("no", 1 - m["fair"], 1 - m["model"], 1 - (m["bid"] or 0.0))):
        if m["book"] not in ("both", side):
            continue
        c = cost(price, m["fee"])
        if c and c < 1:
            sides[side] = dict(side=side, price=clean(price), cost=clean(c), odds=clean(1 / c, 3), fair=clean(p), model=clean(q), edge=clean(p - c), ev=clean(p / c - 1), model_edge=clean(q - c))
    if sides:
        m["best"] = max(sides.values(), key=lambda s: s["edge"])


def is_pick(m: dict[str, Any], plays: float | None = None) -> bool:
    b = m.get("best")
    if not b or b["edge"] < MIN_EDGE or b["ev"] < MIN_EV or not MIN_ODDS <= b["odds"] <= MAX_ODDS:
        return False
    if m.get("ref") is None or (m["ref"] if b["side"] == "yes" else 1 - m["ref"]) < b["cost"]:
        return False
    return m["kind"] != "prop" or (plays or 0) >= PLAYS_NEEDED


def attach(g: GameForecast, event: dict[str, Any] | None, w: dict[str, float], roster: dict[str, int],
           ref: Callable[[dict[str, Any]], float | None] = lambda m: None) -> list[dict[str, Any]]:
    """All markets of a game with the model's chance, sorted by kind and line. ref: the bookmaker's chance (bookmaker.anchor)."""
    out, lost = [], set()
    for m in (event or {}).get("markets") or []:
        m = dict(m)
        if m["kind"] == "prop":
            m["pid"] = find_player(m["player"], g.players, roster)
            if m["pid"] is None or m["pid"] not in g.players:
                if m["pid"] is None:
                    lost.add(m["player"])
                continue
        p = chance(m, g)
        m["model"], m["ref"] = clean(p), ref(m)
        m["w"] = weight(m, w)
        value(m, m["w"])
        out.append(m)
    if lost:
        LOG.warning("%s-%s: no such player on the rosters: %s", g.game["away"], g.game["home"], ", ".join(sorted(lost)))
    order = {"ml": 0, "spread": 1, "total": 2, "team_total": 3, "prop": 4}
    out.sort(key=lambda m: (order[m["kind"]], m.get("player") or m.get("team") or "", m.get("stat") or "", m.get("line") or 0))
    return out


def picks(markets: list[dict[str, Any]], g: GameForecast, top: float = STAKE[1]) -> list[dict[str, Any]]:
    """Every bet of one game that has value at its price. What can really be bought is checked next, then choose()."""
    out = []
    for m in markets:
        p = g.players.get(m["pid"]) if m["kind"] == "prop" else None
        if not is_pick(m, p.plays if p else None):
            continue
        b = m["best"]
        # prices of the token that is bought: "no" at 1 - bid is an order against the bid for "yes"
        bid, ask = (m["bid"], m["ask"]) if b["side"] == "yes" else tuple(clean(1 - x) if x is not None else None for x in (m["ask"], m["bid"]))
        out.append(dict(gid=g.game["gid"], market=m["id"], kind=m["kind"], stat=m["stat"], pid=m.get("pid"), player=m["player"], team=m["team"], line=m["line"], **b,
                        mid=clean(m["mid"] if b["side"] == "yes" else 1 - m["mid"]), ref=clean(m["ref"] if b["side"] == "yes" else 1 - m["ref"]), bid=bid, ask=ask, units=stake(b["fair"], b["cost"], top), liquidity=m["liquidity"], fee=m["fee"],
                        token=(m["tokens"] or [None, None])[0 if b["side"] == "yes" else 1]))
    return sorted(out, key=lambda x: -x["ev"])


def choose(ps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The best game market and the best line of each player (lines of one player win and lose together)."""
    best: dict[Any, dict[str, Any]] = {}
    for p in sorted(ps, key=lambda x: -x["ev"]):
        best.setdefault(p["pid"] if p["kind"] == "prop" else "game", p)
    return list(best.values())


def top_cost(p: dict[str, Any]) -> float:
    """The most a pick may cost, fee included: the required edge and value are still there and the bookmaker still agrees."""
    return min(p["fair"] - MIN_EDGE, p["fair"] / (1 + MIN_EV), 1.0 if p.get("ref") is None else p["ref"])


def limit_price(p: dict[str, Any]) -> float:
    """The highest price at which the pick is still one."""
    lo, hi = 0.0, 1.0
    for _ in range(30):
        c = (lo + hi) / 2
        if c + fee(c, p["fee"]) <= top_cost(p):
            lo = c
        else:
            hi = c
    return math.floor(lo * 1000) / 1000
