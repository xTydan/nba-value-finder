"""One refresh: read results, rosters, injuries and prices, forecast the coming games, grade the finished ones, write the page data.

    python -m nbaedge.build --out site
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from . import MODEL_VERSION, bookmaker, espn, discord, forecast as fc, history, journal, market, polymarket
from .availability import UNCERTAIN, league_report, line_ups_known, players_status, rest_risk
from .book import replay
from .common import (CODES, DATA, LOG, MODELS, NOW, ROOT, TEAMS, WARSAW, clean, day_number, iso, name_key, parse_time, read_json, season_of,
                     team_name, utcnow, write_json)
from .live import MIN_SHOWN, GameForecast, LiveModel, newest_profiles
from .ratings import PROFILE_STATS, PlayerIndex, current_fit, game_rates, replay_teams

AHEAD_HOURS = 54                    # how far ahead games are forecast
PROFILE_COLUMNS = [f"r{h}_{c}" for h in (120, 500) for c in PROFILE_STATS] + ["um", "st30", "pos", "cg"]
WEB = ROOT / "web"
DETAILS = NOW / "details"           # forecasts of the games on the page
HISTORY = ("gid", "kind", "stat", "pid", "player", "team", "line", "side", "cost", "ev", "units", "home", "away", "tip", "date", "at", "status", "actual", "score", "profit", "profit_units", "clv", "dnp")
KEPT = NOW / "record"               # the record between two commits, see journal.take_newer
STAT_ORDER = ["pts", "reb", "ast", "fg3m", "stl", "blk", "tov", "pra", "pr", "pa", "ra", "bs"]


class Sources:
    """What answered and what did not; shown on the page."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def add(self, name: str, ok: bool, note: str) -> None:
        self.rows.append(dict(name=name, ok=ok, note=note))
        (LOG.info if ok else LOG.warning)("%s: %s", name, note)


# ---------------------------------------------------------------- history up to this minute
def load_history(now: datetime, src: Sources) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, list[dict[str, Any]]]:
    """Season files plus everything ESPN has finished since. Returns games, players, stints and the schedule around now."""
    games, players, stints = history.load(last=season_of(now.date()))
    last = games[games.final].date_et.max()
    src.add("Statystyki i posiadania", True, f"mecze do {last[8:]}.{last[5:7]}")
    try:
        fixtures = espn.schedule(now, back=3, ahead=3)
        src.add("Terminarz i wyniki", True, f"{len(fixtures)} meczów w oknie")
    except espn.ESPNError as exc:
        src.add("Terminarz i wyniki", False, "ESPN nie odpowiada, terminarz z plików sezonu")
        LOG.warning("%s", exc)
        lo, hi = iso(now - timedelta(days=3)), iso(now + timedelta(days=3))
        fixtures = [dict(gid=int(r.gid), tip=r.tip, date_et=r.date_et, home=r.home, away=r.away, state="post" if r.final else "pre" if r.tip > iso(now) else "in",
                         final=bool(r.final), hs=None if r.hs != r.hs else int(r.hs), as_=None if r.as_ != r.as_ else int(r.as_), periods=int(r.periods), clock="", neutral=bool(r.neutral),
                         stype=int(r.stype), season=int(r.season), time_known=True) for r in games.itertuples() if lo <= r.tip <= hi]
    done = [g for g in fixtures if g["final"] and g["hs"] is not None]
    known = set(games.gid)
    for g in done:
        if g["gid"] in known:
            i = games.index[games.gid == g["gid"]]
            games.loc[i, ["final", "hs", "as_", "periods"]] = [True, float(g["hs"]), float(g["as_"]), float(g["periods"])]
    fresh = [dict(gid=g["gid"], nba_gid=None, season=g["season"], day=day_number(g["date_et"]), date_et=g["date_et"], tip=g["tip"], stype=g["stype"], neutral=g["neutral"], home=g["home"],
                  away=g["away"], hs=g["hs"], as_=g["as_"], periods=g["periods"], final=True) for g in done if g["gid"] not in known]
    if fresh:
        games = pd.concat([games, pd.DataFrame(fresh)], ignore_index=True)
    have = set(players.gid)
    missing = [g["gid"] for g in done if g["gid"] not in have]
    if missing:
        rows = espn.box_scores(missing)
        if len(rows):
            ids = players.dropna(subset=["nid"]).drop_duplicates("pid", keep="last").set_index("pid").nid
            rows["nid"] = rows.pid.map(ids)
            new = history.finish_players(rows, games, None)
            players = pd.concat([players, new], ignore_index=True).sort_values(["day", "gid", "team", "pid"], kind="stable").reset_index(drop=True)
            src.add("Świeże wyniki", True, f"dodano {new.gid.nunique()} z {len(missing)} zakończonych meczów")
        else:
            src.add("Świeże wyniki", False, f"brak statystyk z {len(missing)} zakończonych meczów")
    games["neutral"] = games.neutral.astype(bool)
    games["final"] = games.final.astype(bool)
    return games, players, stints, fixtures


def recent_roster(players: pd.DataFrame, team: str) -> list[dict[str, Any]]:
    """Players of a team in its last weeks; used when the roster cannot be fetched."""
    p = players.drop_duplicates("pid", keep="last")
    p = p[(p.team == team) & (p.day >= players.day.max() - 21)]
    return [dict(pid=int(r.pid), name=r.name_, position={0: "G", 1: "F", 2: "C"}[int(r.pos)]) for r in p.rename(columns={"name": "name_"}).itertuples()]


def games_missed(games: pd.DataFrame, players: pd.DataFrame, rosters: dict[str, list[dict[str, Any]]]) -> dict[int, int]:
    """How many games of his team in a row a player has missed this season."""
    last = players[players.played].groupby("pid").day.max().to_dict()
    done = games[games.final & (games.season == games.season[games.final].max())]
    out = {}
    for t, roster in rosters.items():
        days = done.day[(done.home == t) | (done.away == t)].to_numpy()
        for p in roster:
            out[p["pid"]] = int((days > last.get(p["pid"], -1)).sum())
    return out


def results_for_grading(games: pd.DataFrame, players: pd.DataFrame, since: int) -> tuple[dict[int, dict[str, Any]], dict[int, dict[int, dict[str, float]]]]:
    g = games[games.final & (games.day >= since) & games.hs.notna()]
    finals = {int(r.gid): dict(hs=r.hs, as_=r.as_) for r in g.itertuples()}
    p = players[players.gid.isin(finals) & players.played].reset_index(drop=True)
    values = {s: fc.actual(p, s) for s in fc.STATS}
    boxes: dict[int, dict[int, dict[str, float]]] = {}
    for i, (gid, pid) in enumerate(zip(p.gid, p.pid)):
        boxes.setdefault(int(gid), {})[int(pid)] = {s: float(v[i]) for s, v in values.items()}
    return finals, boxes


# ---------------------------------------------------------------- page data
BODY = {"ankle": "kostka", "knee": "kolano", "hamstring": "mięsień dwugłowy uda", "calf": "łydka", "achilles": "ścięgno Achillesa", "back": "plecy", "lumbar": "plecy", "spine": "kręgosłup",
        "groin": "pachwina", "hip": "biodro", "shoulder": "bark", "rotator": "bark", "elbow": "łokieć", "wrist": "nadgarstek", "hand": "dłoń", "finger": "palec", "thumb": "kciuk", "foot": "stopa",
        "heel": "pięta", "toe": "palec stopy", "quad": "udo", "quadriceps": "udo", "thigh": "udo", "neck": "szyja", "rib": "żebra", "abdominal": "mięśnie brzucha", "adductor": "przywodziciel",
        "eye": "oko", "nasal": "nos", "nose": "nos", "leg": "noga", "shin": "goleń", "tibia": "piszczel", "acl": "więzadło krzyżowe", "mcl": "więzadło poboczne", "meniscus": "łąkotka", "chest": "klatka piersiowa",
        "pectoral": "mięsień piersiowy", "forearm": "przedramię", "arm": "ręka", "face": "twarz", "facial": "twarz", "head": "głowa", "oblique": "mięśnie brzucha", "plantar": "stopa"}
INJURY = {"sprain": "skręcenie", "strain": "naciągnięcie", "soreness": "ból", "tear": "zerwanie", "torn": "zerwanie", "surgery": "po operacji", "contusion": "stłuczenie", "bruise": "stłuczenie", "fracture": "złamanie",
          "broken": "złamanie", "tendinitis": "zapalenie ścięgna", "tendinopathy": "zapalenie ścięgna", "inflammation": "stan zapalny", "management": "oszczędzanie", "recovery": "powrót po urazie", "tightness": "sztywność",
          "spasms": "skurcze", "impingement": "ucisk", "bursitis": "zapalenie kaletki", "dislocation": "zwichnięcie", "rehabilitation": "rehabilitacja"}
OTHER = {"g league": "G League", "illness": "choroba", "rest": "odpoczynek", "personal": "sprawy osobiste", "not with team": "poza drużyną", "concussion": "wstrząs mózgu", "suspension": "zawieszenie",
         "trade": "w trakcie transferu", "conditioning": "przygotowanie fizyczne", "face mask": "gra w masce", "coach": "decyzja trenera", "health and safety": "protokół zdrowotny"}


def why_pl(text: str | None) -> str:
    """The reason of an absence in Polish; unknown wording stays as the league wrote it."""
    t = re.sub(r"^Injury/Illness\s*-\s*", "", str(text or "")).strip()
    low = t.lower()
    if low in ("", "-", "none"):
        return ""
    words = re.findall(r"[a-z]+", low)
    part = next((BODY[w] for w in words if w in BODY), None)
    kinds = list(dict.fromkeys(INJURY[w] for w in words if w in INJURY))
    if part:
        return part + (": " + kinds[0] if kinds else "")
    return next((v for k, v in OTHER.items() if k in low), t)


def player_rows(g: GameForecast, side: str, status: dict[int, dict[str, Any]], recent: dict[int, list[Any]]) -> list[dict[str, Any]]:
    team = g.game[side]
    out = []
    for p in sorted((p for p in g.players.values() if p.team == team), key=lambda p: -p.minutes() * p.plays):
        s = status.get(p.pid) or {}
        row = dict(pid=p.pid, name=p.name, min=clean(p.minutes(), 1), plays=clean(p.plays, 3), status=s.get("status"), why=why_pl(s.get("why")), nba=p.nba_id,
                   doubt=UNCERTAIN[0] < s.get("p", 1) < UNCERTAIN[1], rating=clean(p._mean(lambda r: r["rating"]), 1), avg={c: clean(p.average(c), 1 if c not in ("stl", "blk", "tov", "fg3m", "bs") else 2) for c in STAT_ORDER})
        if p.minutes() * p.plays >= MIN_SHOWN:
            row["p"] = {c: p.ladder(c) for c in STAT_ORDER}
            row["last"] = recent.get(p.pid) or []
        out.append(row)
    return out


def recent_games(players: pd.DataFrame, pids: set[int], n: int = 10) -> dict[int, list[Any]]:
    """Last games of the players: [date, opponent, home, minutes, pts, reb, ast, 3pm, stl, blk, tov]."""
    p = players[players.pid.isin(pids) & players.played].groupby("pid").tail(n)
    out: dict[int, list[Any]] = {}
    for r in p.itertuples():
        out.setdefault(int(r.pid), []).append([r.date_et, r.opp, int(r.home_f), round(r.mm), int(r.pts), int(r.oreb + r.dreb), int(r.ast), int(r.fg3m), int(r.stl), int(r.blk), int(r.tov)])
    return {k: v[::-1] for k, v in out.items()}


def team_form(games: pd.DataFrame, now: datetime) -> dict[str, dict[str, Any]]:
    """Record of the season and the last ten results."""
    season = season_of(now.date())
    g = games[games.final & (games.season == season) & games.hs.notna()].sort_values("tip")
    out: dict[str, dict[str, Any]] = {t: dict(w=0, l=0, last=[]) for t in CODES}
    for r in g.itertuples():
        for t, own, other, opp, home in ((r.home, r.hs, r.as_, r.away, 1), (r.away, r.as_, r.hs, r.home, 0)):
            won = own > other
            out[t]["w" if won else "l"] += 1
            out[t]["last"] = ([[r.date_et, opp, home, int(own), int(other)]] + out[t]["last"])[:10]
    return out


def token(m: dict[str, Any]) -> str | None:
    """Token of "yes" for the price refresh in the browser; left out where the book cannot be used."""
    return m["tokens"][0] if m["tokens"] and m["ok"] and 0.04 < m["mid"] < 0.96 else None


def market_rows(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Markets of the game itself; the page works out fair chance and value by the same rules (web/rules.js)."""
    return [{k: m.get(k) for k in ("kind", "team", "line", "bid", "ask", "model", "w", "fee", "liquidity", "ref")} | {"token": token(m)} | ({"thin": m["thin"]} if "thin" in m else {}) for m in markets]


def closest(offers: list[tuple[GameForecast, dict[str, Any]]]) -> None:
    """For the log: how many prices could be compared with a bookmaker and which came closest to being a pick."""
    seen = [(g, m, m["best"]) for g, m in offers if m.get("best") and m.get("ref") is not None]
    good = [x for x in seen if x[2]["edge"] >= market.MIN_EDGE and x[2]["ev"] >= market.MIN_EV]
    LOG.info("%s offers to compare with the bookmaker, %s with an edge of %.0f points and a value of %.0f%%, %s of them confirmed by him", len(seen), len(good), 100 * market.MIN_EDGE, 100 * market.MIN_EV, sum(market.is_pick(m, 1.0) for _, m, _ in good))
    for g, m, b in sorted(seen, key=lambda x: -x[2]["edge"])[:12]:
        side = lambda p: 100 * (p if b["side"] == "yes" else 1 - p)  # noqa: E731,B023
        LOG.info("  %s %s %s %s: cost %.1f, model %.1f, bookmaker %.1f, edge %.1f, $%.0f", m.get("player") or f"{g.game['away']}-{g.game['home']} {m['kind']} {m.get('team') or ''}", b["side"], m["line"], m["stat"] or "",
                 100 * b["cost"], side(m["model"]), side(m["ref"]), 100 * b["edge"], m["liquidity"] or 0)


def prop_rows(markets: list[dict[str, Any]]) -> list[list[Any]]:
    """Player lines, short form: player, statistic, line, bid, ask, model, fee, liquidity, token, the bookmaker's chance and, when
    next to nothing is on offer, how many dollars."""
    return [[m["pid"], m["stat"], m["line"], m["bid"], m["ask"], m["model"], m["fee"], m["liquidity"], token(m), m["ref"]] + ([m["thin"]] if "thin" in m else []) for m in markets if m["kind"] == "prop"]


def pick_rows(picks: list[dict[str, Any]], g: GameForecast, url: str) -> list[dict[str, Any]]:
    out = []
    for p in picks:
        f = g.players.get(p["pid"]) if p.get("pid") else None
        out.append(p | dict(home=g.game["home"], away=g.game["away"], tip=g.game["tip"], date=g.game["date_et"], url=url, limit=market.limit_price(p),
                            average=clean(f.average(p["stat"]), 1) if f else None, minutes=clean(f.minutes(), 1) if f else None, plays=clean(f.plays, 3) if f else None,
                            pteam=f.team if f else None))
    return out


def ratings_table(m: LiveModel, form: dict[str, dict[str, Any]], forecasts: list[GameForecast]) -> list[dict[str, Any]]:
    """Team fit of all teams (points per 100 possessions against an average team) with the season record."""
    rows = []
    for t, i in m.teams.ix.items():
        o, d = float(m.teams.r[i]), float(-m.teams.r[30 + i])
        rows.append(dict(code=t, name=team_name(t), offence=clean(o, 1), defence=clean(d, 1), rating=clean(o + d, 1), pace=clean(m.teams.pace + m.teams.rp[i], 1), w=form[t]["w"], l=form[t]["l"]))
    today = {}
    for g in forecasts:
        for side in ("home", "away"):
            today.setdefault(g.game[side], g.teams[side]["rating"])
    for r in rows:
        r["today"] = today.get(r["code"])                     # with tonight's expected line-up
    return sorted(rows, key=lambda r: -r["rating"])


def find_event(events: list[dict[str, Any]], game: dict[str, Any]) -> dict[str, Any] | None:
    """Polymarket's event of a game. Two teams sometimes meet twice in three days, so the date must be the same too, or the
    start within 3 hours when one side has the date wrong."""
    same = [e for e in events if {e["home"], e["away"]} == {game["home"], game["away"]}]
    exact = next((e for e in same if e["date_et"] == game["date_et"]), None)
    return exact or next((e for e in same if e.get("starts") and abs(parse_time(e["starts"]) - parse_time(game["tip"])) <= timedelta(hours=3)), None)


# ---------------------------------------------------------------- the refresh
def build(now: datetime, out: Path, models_dir: Path = MODELS, data: Path = DATA, details: Path = DETAILS) -> dict[str, Any]:
    """Returns what is written to data/index.json. data: the record (journal); details: forecasts of the games shown now."""
    src = Sources()
    book_file, lines_dir = data / "journal.json", data / "lines"
    models = fc.Models(models_dir)
    games, players, stints, fixtures = load_history(now, src)
    # ratings and the player book as they stand now
    a, f, book = replay(players, PROFILE_COLUMNS)
    index = PlayerIndex(stints)
    fit = current_fit(stints, index)
    _, teams = replay_teams(game_rates(games, stints))
    nba_id = {int(p): int(n) for p, n in players.dropna(subset=["nid"]).drop_duplicates("pid", keep="last")[["pid", "nid"]].itertuples(index=False)}
    horizon = iso(now + timedelta(hours=AHEAD_HOURS))
    coming = [g for g in fixtures if g["state"] == "pre" and parse_time(g["tip"]) > now - journal.LATE_START and g["tip"] <= horizon]
    first_day = day_number(coming[0]["date_et"]) if coming else day_number(now.date())
    model = LiveModel(models, book, fit, index, teams, newest_profiles(a, f, index), nba_id, first_day)
    # rosters, injuries, prices
    need = sorted({t for g in coming for t in (g["home"], g["away"])})
    rosters = espn.rosters(need)
    missing = [t for t in need if t not in rosters]
    rosters |= {t: recent_roster(players, t) for t in missing}
    src.add("Składy", not missing, f"{len(need) - len(missing)} z {len(need)} drużyn" if need else "brak meczów w oknie")
    try:
        injuries = espn.injuries()
        src.add("Kontuzje (ESPN)", True, f"{len(injuries)} zawodników na liście")
    except espn.ESPNError as exc:
        LOG.warning("%s", exc)
        injuries = {}
        src.add("Kontuzje (ESPN)", False, "ESPN nie odpowiada")
    report, report_at = league_report(now) if coming else ({}, None)
    listed = {(t, n) for (_, t), r in report.items() for n in r["players"]}
    unknown = sorted(f"{t} {n}" for t, n in listed if t in rosters and n not in {name_key(p["name"]) for p in rosters[t]})
    if unknown:
        LOG.info("In the league's report but not on the rosters: %s", ", ".join(unknown))
    src.add("Oficjalny raport NBA", bool(report), f"z {parse_time(report_at).astimezone(WARSAW):%H:%M}, {sum(r['submitted'] for r in report.values())} zgłoszeń drużyn, {len(listed)} zawodników" if report_at
            else "niedostępny, używana lista ESPN")
    nba_gid = dict(zip(games.gid, games.nba_gid))
    nightly = history.official_report(season_of(now.date()), [str(nba_gid.get(g["gid"])) for g in coming if nba_gid.get(g["gid"])]) if coming else {}
    try:
        events = polymarket.events(now) if coming else []
        src.add("Kursy Polymarket", bool(events) or not coming, f"{len(events)} meczów, {sum(len(e['markets']) for e in events)} rynków")
    except polymarket.PolymarketError as exc:
        LOG.warning("%s", exc)
        events = []
        src.add("Kursy Polymarket", False, "Polymarket nie odpowiada")
    dk = bookmaker.all_lines([g["gid"] for g in coming])
    offered = sum(bool(x["props"]) for x in dk.values())
    src.add("Linie DraftKings", not any(x.get("failed") for x in dk.values()), f"{sum(bool(x['game']) for x in dk.values())} meczów, propsy w {offered} ({sum(len(x['props']) for x in dk.values())} linii)")
    # NBA games start about 10 minutes after the scheduled time. Until ESPN shows that a game is on, its prices are still prices
    # before the start; ask again now that they have been read, so that no price from the game itself is stored
    if any(parse_time(g["tip"]) <= now for g in coming):
        try:
            waiting_ = {x["gid"] for x in espn.schedule(now, 1, 0) if x["state"] == "pre"}
        except espn.ESPNError:
            waiting_ = set()
        coming = [g for g in coming if parse_time(g["tip"]) > now or g["gid"] in waiting_]
    # forecasts, day by day
    missed = games_missed(games, players, rosters)
    nights = {(x["date_et"], t) for x in fixtures for t in (x["home"], x["away"])}
    before = lambda g: (datetime.fromisoformat(g["date_et"]) - timedelta(days=1)).strftime("%Y-%m-%d")  # noqa: E731
    rest = rest_risk(games, players, season_of(now.date())) if coming else {}
    status = {(g["gid"], t): players_status(g, t, rosters[t], now, injuries, report, nightly, nba_id, nba_gid.get(g["gid"]), missed, rest if (before(g), t) in nights else None)
              for g in coming for t in (g["home"], g["away"])}
    known = {g["gid"]: line_ups_known(g, report, now) for g in coming}
    forecasts: list[GameForecast] = []
    for date in sorted({g["date_et"] for g in coming}):
        waiting: dict[str, list[int]] = {}
        for x in fixtures:
            if not x["final"] and x["date_et"] < date:
                for t in (x["home"], x["away"]):
                    waiting.setdefault(t, []).append(day_number(x["date_et"]))
        forecasts += model.day([g for g in coming if g["date_et"] == date], rosters, status, waiting)
    blend = models.params["blend"]
    j = journal.load(book_file)
    top = market.top_stake(sum(x["status"] in ("won", "lost") for x in j["picks"]))
    form = team_form(games, now)
    recent = recent_games(players, {p for g in forecasts for p in g.players})
    summaries, all_picks, props = [], [], []
    shutil.rmtree(out / "data", ignore_errors=True)
    (out / "data").mkdir(parents=True, exist_ok=True)
    details.mkdir(parents=True, exist_ok=True)
    ready = []
    for g in forecasts:
        ev = find_event(events, g.game)
        if ev and ev["home"] != g.game["home"]:
            LOG.warning("Polymarket lists %s-%s the other way round; its game markets are skipped", g.game["away"], g.game["home"])
            ev = {**ev, "markets": [m for m in ev["markets"] if m["kind"] == "prop"]}
        names = {name_key(p["name"]): p["pid"] for t in (g.game["home"], g.game["away"]) for p in rosters[t]}
        markets = market.attach(g, ev, blend, names, bookmaker.anchor(g, dk.get(g.game["gid"])))
        # before the injury reports are in, the market often knows more about the line-ups than the model: no picks yet
        ready.append((g, ev, markets, market.picks(markets, g, top) if known[g.game["gid"]] and parse_time(g.game["tip"]) > now else []))
    wanted = [(p["token"], market.limit_price(p)) for *_, ps in ready for p in ps if p["token"]]
    books = polymarket.depth(wanted) if wanted else {}
    for g, ev, markets, ps in ready:
        by_id = {m["id"]: m for m in markets}
        for p in ps:
            p["depth"] = books.get(p["token"])
            if p["depth"] is not None and p["depth"] < market.MIN_DEPTH:
                by_id[p["market"]]["thin"] = p["depth"]       # the page must not call this value either
                LOG.info("Too little on offer: %s %s %s %s at %s, $%.2f up to %.3f", p["player"] or p["kind"], p["stat"] or "", p["side"], p["line"], p["price"], p["depth"], market.limit_price(p))
        ps[:] = pick_rows(market.choose([p for p in ps if p["depth"] is None or p["depth"] >= market.MIN_DEPTH]), g, ev["url"] if ev else "")
        all_picks += ps
    market.share_out(all_picks)
    closest([(g, m) for g, _, markets, _ in ready for m in markets])
    for g, ev, markets, rows in ready:
        journal.record(j, g, markets, rows, now, blend["game"])
        gm = g.game
        st = {side: status[(gm["gid"], gm[side])] for side in ("home", "away")}
        ml = next((m for m in markets if m["kind"] == "ml"), None)
        summary = dict(gid=gm["gid"], tip=gm["tip"], date=gm["date_et"], home=gm["home"], away=gm["away"], state="pre", neutral=gm["neutral"], known=known[gm["gid"]], p=clean(g.home_wins()),
                       margin=clean(g.margin, 1), total=clean(g.total, 1), home_pts=clean((g.total + g.margin) / 2, 1), away_pts=clean((g.total - g.margin) / 2, 1),
                       ml=market_rows([ml])[0] if ml else None, markets=len(markets), picks=len(rows), url=ev["url"] if ev else None,
                       doubts=sum(UNCERTAIN[0] < x["p"] < UNCERTAIN[1] and pid in g.players for s in st.values() for pid, x in s.items()))
        summaries.append(summary)
        detail = summary | dict(pace=clean(g.pace, 1), chance=g.ladders(), at=iso(now),
                                teams={side: g.teams[side] | dict(record=form[gm[side]], players=player_rows(g, side, st[side], recent), out=[x | dict(why=why_pl(x["why"])) for x in g.missing[side]]) for side in ("home", "away")},
                                game_markets=market_rows([m for m in markets if m["kind"] != "prop"]), prop_markets=prop_rows(markets))
        write_json(details / f"{gm['gid']}.json", detail)
        LOG.info("%s %s at %s: %s to win %.1f%% (market %s), margin %.1f, total %.1f, %s markets, %s picks, reports %s, out: %s, in doubt: %s", gm["tip"], gm["away"], gm["home"], gm["home"], 100 * g.home_wins(),
                 f"{100 * ml['mid']:.1f}%" if ml and ml["ok"] else "none", g.margin, g.total, len(markets), len(rows), "in" if known[gm["gid"]] else "missing", sum(x["status"] != "None" for side in g.missing.values() for x in side), summary["doubts"])
        lines = prop_rows(markets)
        if lines:
            who = {m[0] for m in lines}
            props.append(dict(gid=gm["gid"], known=known[gm["gid"]], lines=lines, players={p.pid: dict(name=p.name, team=p.team, plays=clean(p.plays, 3), avg={c: clean(p.average(c), 1) for c in STAT_ORDER}) for p in g.players.values() if p.pid in who}))
    # results
    finals, boxes = results_for_grading(games, players, day_number(now.date()) - 12)
    graded = journal.grade(j, finals, boxes, now, lines_dir)
    if graded:
        LOG.info("Graded %s games", graded)
    # games that have started keep the last forecast made before the start
    shown = {g["gid"] for g in summaries}
    since = iso(now - timedelta(hours=30))
    for x in fixtures:
        e = j["games"].get(str(x["gid"]))
        if x["gid"] not in shown and x["tip"] >= since and x["state"] != "pre":
            old = read_json(details / f"{x['gid']}.json") or {}
            base = {k: old.get(k) for k in ("p", "margin", "total", "home_pts", "away_pts", "ml", "url")}
            if e and not old:
                base |= dict(p=e["p"], margin=e["margin"], total=e["total"], home_pts=clean((e["total"] + e["margin"]) / 2, 1), away_pts=clean((e["total"] - e["margin"]) / 2, 1))
            s = dict(gid=x["gid"], tip=x["tip"], date=x["date_et"], home=x["home"], away=x["away"], state="post" if x["final"] else "in", clock=x["clock"], hs=x["hs"], as_=x["as_"],
                     neutral=x["neutral"], markets=0, picks=0, doubts=0, **base)
            summaries.append(s)
            if old:
                write_json(details / f"{x['gid']}.json", old | {k: s[k] for k in ("state", "clock", "hs", "as_")})
    summaries.sort(key=lambda g: (g["tip"], g["gid"]))
    for g in summaries:
        path = details / f"{g['gid']}.json"
        g["detail"] = path.exists()
        if path.exists():
            shutil.copy2(path, out / "data" / f"game-{g['gid']}.json")
    for path in details.glob("*.json"):                       # old details are not needed any more
        if int(path.stem) not in {g["gid"] for g in summaries}:
            path.unlink()
    all_picks.sort(key=lambda p: -p["ev"])
    journal.save(j, book_file, now)
    params = models.params
    report_ = read_json(models_dir / "report.json") or {}
    history_picks = sorted((p for p in j["picks"]), key=lambda p: (p["tip"], p["at"]), reverse=True)
    payload = dict(
        version=MODEL_VERSION, generated_at=iso(now), trained_at=params.get("trained_at"), last_game=str(games[games.final].date_et.max()), player_games=int(players.played.sum()),
        games_known=int(games.final.sum()), possessions=int(stints.n.sum()), sources=src.rows, blend=blend,
        rules=dict(min_edge=market.MIN_EDGE, min_ev=market.MIN_EV, max_odds=market.MAX_ODDS, min_odds=market.MIN_ODDS, kelly=market.KELLY, stake=[market.STAKE[0], top], trial=list(market.TRIAL), night=market.NIGHT,
                   max_gap=polymarket.MAX_GAP, far=polymarket.FAR, margin=polymarket.MARGIN,
                   min_liquidity=polymarket.MIN_LIQUIDITY, plays=market.PLAYS_NEEDED, void_days=journal.VOID_AFTER.days),
        teams={t: dict(name=team_name(t), city=v[2], nick=v[3], color=v[4], espn=v[0]) for t, v in TEAMS.items()},
        games=summaries, picks=all_picks, ratings=ratings_table(model, form, forecasts), record=journal.summary(j, lines_dir, blend["props"]),
        history=dict(picks=[{k: p.get(k) for k in HISTORY} for p in history_picks], games=sorted(({"gid": int(k), **{c: e.get(c) for c in ("tip", "date", "home", "away", "p", "margin", "total", "mid", "fair", "status", "hs", "as_", "correct")}, **journal.favourite(e)}
                                                               for k, e in j["games"].items() if e["status"] == "final"), key=lambda e: e["tip"], reverse=True)),
        report=report_)
    write_json(out / "data" / "index.json", payload)
    write_json(out / "data" / "props.json", dict(generated_at=iso(now), games=props))
    LOG.info("%s games, %s picks, %s prop markets, %s of them with a price to trust", len(summaries), len(all_picks), sum(len(x["lines"]) for x in props),
             sum(m["ok"] for _, _, markets, _ in ready for m in markets if m["kind"] == "prop"))
    return payload


def next_refresh(games: list[dict[str, Any]], now: datetime) -> int | None:
    """Minutes to wait before the next refresh, None when the few scheduled runs of the day are enough. The league renews its
    injury report every 15 minutes and the last changes of the line-ups come shortly before the start."""
    way = 3                                                           # minutes from one refresh to the prices of the next, without the wait
    tips = [(parse_time(g["tip"]) - now).total_seconds() / 60 for g in games if g["state"] == "pre"]
    # the closing price: a refresh 7 minutes after the scheduled time, shortly before the ball really goes up
    closing = min((t + 7 for t in tips if t + 7 > way), default=None)
    if closing is None or closing > 9 * 60:
        return None
    wait = 12 if closing <= 3 * 60 + 7 else 27
    return max(1, int(closing) - way) if closing <= wait + way + 5 else wait


def main() -> int:
    p = argparse.ArgumentParser(description="Refresh the NBA EDGE page.")
    p.add_argument("--out", type=Path, default=ROOT / "site")
    p.add_argument("--now", help="pretend it is this moment (ISO time), for tests")
    p.add_argument("--data", type=Path, default=DATA, help="folder of the record")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    now = parse_time(args.now) if args.now else utcnow()
    args.out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(WEB, args.out, dirs_exist_ok=True)
    due = journal.take_newer(KEPT, args.data, now)
    page = build(now, args.out, data=args.data)
    (args.out / discord.FILE).write_bytes(discord.workbook(journal.load(args.data / "journal.json")["picks"], now))
    journal.copy(args.data, KEPT)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"commit={'true' if due else 'false'}\nwait={next_refresh(page['games'], now) or ''}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

