"""Forecast of the coming games: expected line-ups, scenarios for uncertain players, chances for any line."""
from __future__ import annotations

from datetime import datetime
from itertools import product
from typing import Any

import numpy as np
import pandas as pd

from . import forecast as fc, shapes
from .availability import UNCERTAIN
from .book import DRESSED, Book
from .common import LOG, clean, day_number, parse_time, team_name
from .history import POSITION
from .ratings import PlayerFit, PlayerIndex, TeamFit, prior_vector, profile

MAX_SCENARIO_PLAYERS = 4            # uncertain players per team that are played through both ways (16 line-ups)
MIN_SHOWN = 6.0                     # expected minutes below which a player is only listed


class PlayerForecast:
    """A player's statistics over all line-up scenarios in which he plays."""

    def __init__(self, pid: int, name: str, team: str, chance: float):
        self.pid, self.name, self.team = pid, name, team
        self.available = chance                                     # chance of being available (injury report)
        self.rows: list[dict[str, Any]] = []                        # one per scenario: w (sums to 1), pplay, minutes, stats
        self.nba_id: int | None = None

    @property
    def plays(self) -> float:
        """Chance that he takes the court at all; without it every "over" on Polymarket loses."""
        return self.available * sum(r["w"] * r["pplay"] for r in self.rows)

    def _mean(self, get: Any) -> float:
        t = sum(r["w"] * r["pplay"] for r in self.rows)
        return sum(r["w"] * r["pplay"] * get(r) for r in self.rows) / max(t, 1e-9)

    def minutes(self) -> float:
        return self._mean(lambda r: r["minutes"])

    def average(self, stat: str) -> float:
        """Expected value if he plays."""
        return self._mean(lambda r: r["stats"][stat][0])

    def at_least(self, stat: str, k: int) -> float:
        """P(statistic >= k) if he plays."""
        return float(self._mean(lambda r: float(shapes.at_least(stat, k, *(np.array([x]) for x in r["stats"][stat]))[0])))

    def ladder(self, stat: str, floor: float = 0.004) -> list[int]:
        """P(statistic >= 1, 2, 3 ...) if he plays, in thousandths, until it is negligible."""
        n = int(max(6, 3.2 * self.average(stat) + 10))
        k = np.arange(1, n + 1)
        t = sum(r["w"] * r["pplay"] for r in self.rows)
        p = sum(r["w"] * r["pplay"] * shapes.at_least(stat, k, *(np.full(n, x) for x in r["stats"][stat])) for r in self.rows) / max(t, 1e-9)
        keep = np.flatnonzero(p >= floor)
        return [int(round(1000 * x)) for x in p[:(keep[-1] + 1 if len(keep) else 1)]]


class GameForecast:
    """The final score over all pairs of line-up scenarios."""

    def __init__(self, game: dict[str, Any], w: np.ndarray, margin: np.ndarray, total48: np.ndarray, pace: float, shape: fc.GameShape):
        self.game, self.w, self.m, self.t, self.pace, self.shape = game, w, margin, total48, pace, shape
        self.players: dict[int, PlayerForecast] = {}
        self.missing: dict[str, list[dict[str, Any]]] = {}
        self.teams: dict[str, dict[str, Any]] = {}

    def _avg(self, x: np.ndarray) -> float:
        return float((self.w * x).sum())

    @property
    def margin(self) -> float:
        return self._avg(self.m)

    @property
    def total(self) -> float:
        return self._avg(self.shape.expected_total(self.t, self.m))

    def home_wins(self) -> float:
        return self._avg(self.shape.home_wins(self.m))

    def home_covers(self, line: float) -> float:
        return self._avg(self.shape.home_covers(self.m, line))

    def over(self, line: float) -> float:
        return self._avg(self.shape.over(self.t, self.m, line))

    def team_over(self, team: str, line: float) -> float:
        side = 1 if team == self.game["home"] else -1
        return self._avg(self.shape.team_over((self.t + side * self.m) / 2, self.m, line))

    def ladders(self, reach: int = 40) -> dict[str, list[Any]]:
        """Chances of all lines around the forecast, for the page: {what: [first line, [P(more than line), next line ...]]} in thousandths."""
        row = lambda first, p: [first, [int(round(1000 * p(first + i))) for i in range(2 * reach + 1)]]  # noqa: E731
        near = lambda x: float(np.floor(x)) + 0.5 - reach  # noqa: E731
        home, away = self.game["home"], self.game["away"]
        return dict(margin=row(near(0), self.home_covers), total=row(near(self.total), self.over), home=row(near((self.total + self.margin) / 2), lambda x: self.team_over(home, x)),
                    away=row(near((self.total - self.margin) / 2), lambda x: self.team_over(away, x)))


class LiveModel:
    def __init__(self, models: fc.Models, book: Book, fit: PlayerFit, index: PlayerIndex, teams: TeamFit, last_z: dict[str, np.ndarray],
                 nba_id: dict[int, int], day: int):
        """last_z: newest box-score profile per column of the player fit (col, z, um, day), see `newest_profiles`."""
        self.models, self.book, self.teams, self.index, self.nba_id = models, book, teams, index, nba_id
        coef = np.asarray(models.params["profile"])
        k = last_z["z"].shape[1]
        weight = last_z["um"] * (last_z["day"] > day - 40)
        if not weight.sum():                                         # long break: the newest profiles stand for the league
            weight = last_z["um"]
        t = max(weight.sum(), 1e-9)
        self.center = [float((last_z["z"] @ coef[i * k:(i + 1) * k] * weight).sum() / t) for i in range(2)]
        self.coef, self.k = coef, k
        self.rating = fit.solve(day, prior_vector(coef, last_z["z"], last_z["col"], weight, index.n))

    def player_ratings(self, pids: list[int], f: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """Offence and defence per possession; players without possessions so far get what their profile says."""
        z = profile(f)
        col = self.index.of([self.nba_id.get(p, -1) for p in pids])
        off, dfn = (z @ self.coef[i * self.k:(i + 1) * self.k] - self.center[i] for i in range(2))
        return np.where(col >= 0, self.rating[col], off), np.where(col >= 0, self.rating[self.index.n + col], dfn)

    # ------------------------------------------------------------ line-ups
    def _line_ups(self, team: str, day: int, roster: list[dict[str, Any]], status: dict[int, dict[str, Any]]) -> tuple[list[tuple[float, list[int]]], dict[int, float]]:
        """[(weight, players)] of one team and the chance of every player who is taken as playing."""
        may = [p for p in roster if status[p["pid"]]["p"] > UNCERTAIN[0]]
        self.book.grow([p["pid"] for p in may])
        idx = np.array([self.book.index[p["pid"]] for p in may], int)
        for p, i in zip(may, idx):
            self.book.pos[i] = POSITION.get(p["position"], 1)
        role = self.book.expected_role(idx, np.full(len(idx), self.book.teams[team]), day) if len(idx) else np.zeros(0)
        order = [may[i] for i in np.argsort(-role, kind="stable")]
        rank = {p["pid"]: i for i, p in enumerate(order)}
        chance = {p["pid"]: status[p["pid"]]["p"] for p in order}
        open_ = [p["pid"] for p in order if UNCERTAIN[0] < chance[p["pid"]] < UNCERTAIN[1]]
        tested = [p for p in open_ if rank[p] < DRESSED][:MAX_SCENARIO_PLAYERS]
        sure = [p["pid"] for p in order if p["pid"] not in tested and (chance[p["pid"]] >= UNCERTAIN[1] or chance[p["pid"]] >= 0.5)]
        out = []
        for take in product((True, False), repeat=len(tested)):
            w = float(np.prod([chance[p] if t else 1 - chance[p] for p, t in zip(tested, take)])) if tested else 1.0
            players = sorted(sure + [p for p, t in zip(tested, take) if t], key=rank.get)[:DRESSED]
            out.append((w, players))
        return out, {p: (1.0 if p in tested else chance[p]) for p in sure + tested}

    # ------------------------------------------------------------ one day
    def day(self, games: list[dict[str, Any]], rosters: dict[str, list[dict[str, Any]]], status: dict[tuple[int, str], dict[int, dict[str, Any]]],
            unfinished: dict[str, list[int]]) -> list[GameForecast]:
        """Forecast all games of one date. status: (game, team) -> availability.players_status; unfinished: days of earlier
        games of a team without a result yet."""
        day = day_number(games[0]["date_et"])
        self.book.new_season(games[0]["season"])
        self.teams.start_day(day, games[0]["season"])
        rows, units = [], []                      # rows: (unit, pid); units: game, side, weight
        chances: dict[tuple[int, str], dict[int, float]] = {}
        for g in games:
            for side, team, opp in (("home", g["home"], g["away"]), ("away", g["away"], g["home"])):
                line_ups, chances[(g["gid"], team)] = self._line_ups(team, day, rosters[team], status[(g["gid"], team)])
                for w, players in line_ups:
                    units.append(dict(gid=g["gid"], side=side, team=team, opp=opp, w=w))
                    rows += [(len(units) - 1, p) for p in players]
        unit = np.array([r[0] for r in rows])
        pids = [r[1] for r in rows]
        idx = np.array([self.book.index[p] for p in pids])
        ix = self.book.teams
        d = dict(pid=idx, team=np.array([ix[units[u]["team"]] for u in unit]), opp=np.array([ix[units[u]["opp"]] for u in unit]), pos=self.book.pos[idx].copy(), unit=unit)
        raw, _ = self.book.before(d, day, {ix[t]: v for t, v in unfinished.items()})
        f = pd.DataFrame(raw)
        playoff = {g["gid"]: g["stype"] == 3 for g in games}
        f["playoff"] = [float(playoff[units[u]["gid"]]) for u in unit]
        f["b2b"] = (f.rest == 1).astype(float)
        f["home"] = [float(units[u]["side"] == "home") for u in unit]
        pmin, pplay = self.models.minutes(f, unit, second=False)
        off, dfn = self.player_ratings(pids, f)
        w1 = pmin * pplay
        uo, ud = fc.unit_strength(off, dfn, w1, unit)
        n = len(units)
        ub2b = np.zeros(n)
        ub2b[unit] = f.b2b
        weight = np.array([u["w"] for u in units])
        lineup = {c: np.bincount(unit, w1 * f["r120_" + c].to_numpy(float), n) / np.maximum(np.bincount(unit, w1, n), 1e-9) for c in fc.OPP_LINEUP}
        spr, tot, pace = np.zeros(n), np.zeros(n), np.zeros(n)
        faced = {c: np.zeros(n) for c in fc.OPP_LINEUP}
        out: list[GameForecast] = []
        for g in games:
            h = np.array([i for i, u in enumerate(units) if u["gid"] == g["gid"] and u["side"] == "home"])
            a = np.array([i for i, u in enumerate(units) if u["gid"] == g["gid"] and u["side"] == "away"])
            hh, aa = np.repeat(h, len(a)), np.tile(a, len(h))
            th, ta, tp = self.teams.predict(g["home"], g["away"], g["neutral"])
            x = fc.game_inputs(uo[hh], ud[hh], uo[aa], ud[aa], dict(t_h=th, t_a=ta, t_pace=tp, t_base=self.teams.base), ub2b[hh], ub2b[aa], g["neutral"],
                               g["home"] in ("DEN", "UTA") and not g["neutral"], g["stype"] == 3)
            m, t, p = self.models.margin(x)
            shape = (len(h), len(a))
            m2, t2, p2 = (np.broadcast_to(v, len(hh)).reshape(shape) for v in (m, t, p))
            spr[h], tot[h], pace[h] = m2 @ weight[a], t2 @ weight[a], p2 @ weight[a]
            spr[a], tot[a], pace[a] = -(weight[h] @ m2), weight[h] @ t2, weight[h] @ p2
            for c in fc.OPP_LINEUP:
                faced[c][h], faced[c][a] = weight[a] @ lineup[c][a], weight[h] @ lineup[c][h]
            gf = GameForecast(g, weight[hh] * weight[aa], np.asarray(m, float), np.asarray(t, float), float(weight[h] @ p2 @ weight[a]), self.models.shape)
            gf.teams = {side: self._team(g[side], uo[i], ud[i], weight[i], bool(ub2b[i[0]]), float(raw["rest"][np.flatnonzero(unit == i[0])[0]]) if (unit == i[0]).any() else 3.0)
                        for side, i in (("home", h), ("away", a))}
            out.append(gf)
        fc.add_game(f, spr[unit], tot[unit], pace[unit])
        for c in fc.OPP_LINEUP:
            f["ol_" + c] = faced[c][unit]
        f["pmin"], f["pplay"] = self.models.minutes(f, unit, second=True)
        first = fc.structural(f)
        stats = {}
        for s in fc.STATS:
            mu = self.models.statistic(s, f, first)
            stats[s] = (mu, *self.models.spread(s, f, mu))
        by_game = {gf.game["gid"]: gf for gf in out}
        names = {p["pid"]: p["name"] for g in games for t in (g["home"], g["away"]) for p in rosters[t]}
        for r, (u, pid) in enumerate(rows):
            un = units[u]
            gf = by_game[un["gid"]]
            if pid not in gf.players:
                gf.players[pid] = PlayerForecast(pid, names[pid], un["team"], chances[(un["gid"], un["team"])][pid])
                gf.players[pid].nba_id = self.nba_id.get(pid)
            gf.players[pid].rows.append(dict(w=un["w"], pplay=float(f.pplay.iat[r]), minutes=float(f.pmin.iat[r]), rating=float(off[r] + -dfn[r]) * 100,
                                             um=float(f.um.iat[r]), stats={s: tuple(float(v[r]) for v in stats[s]) for s in fc.STATS}))
        for gf in out:
            for p in gf.players.values():
                p.available = p.available * sum(r["w"] for r in p.rows) if p.available < 1 else sum(r["w"] for r in p.rows)
                t = sum(r["w"] for r in p.rows)
                for r in p.rows:
                    r["w"] /= t
            for side in ("home", "away"):
                team = gf.game[side]
                st = status[(gf.game["gid"], team)]
                gf.missing[side] = [dict(pid=p["pid"], name=p["name"], **{k: st[p["pid"]][k] for k in ("status", "why", "p")}) for p in rosters[team] if st[p["pid"]]["p"] <= UNCERTAIN[0]]
        LOG.info("%s: %s games, %s line-ups, %s rows", games[0]["date_et"], len(games), n, len(rows))
        return out

    def _team(self, code: str, off: np.ndarray, dfn: np.ndarray, w: np.ndarray, b2b: bool, rest: float) -> dict[str, Any]:
        o, d = float((off * w).sum()) * 100, float((dfn * w).sum()) * 100
        return dict(code=code, name=team_name(code), offence=clean(o, 1), defence=clean(-d, 1), rating=clean(o - d, 1), b2b=b2b, rest=int(rest))


def newest_profiles(a: pd.DataFrame, f: pd.DataFrame, index: PlayerIndex) -> dict[str, np.ndarray]:
    """The last box-score profile of every player who has possessions."""
    col = index.of(a.nid)
    last = pd.DataFrame(dict(col=col, row=np.arange(len(a))))[col >= 0].drop_duplicates("col", keep="last")
    rows = last.row.to_numpy()
    part = f.iloc[rows]
    return dict(col=last.col.to_numpy(), z=profile(part), um=part.um.to_numpy(float), day=a.day.to_numpy()[rows])


def hours_to(game: dict[str, Any], now: datetime) -> float:
    return (parse_time(game["tip"]) - now).total_seconds() / 3600
