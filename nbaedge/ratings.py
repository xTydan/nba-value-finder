"""Ratings: one joint fit of all players on every possession of the last years, plus a joint fit of the teams.

The principle is the one of CS2EDGE: all games are fitted together, each weighted 0.5^(age / half-life), with a prior for
everybody, so a result travels through common opponents and nobody climbs by beating weak teams only. In the NBA the unit is
the possession and the players on court are known, so the fit is made for players:

    points per possession = league average + sum(offence of 5) + sum(defence of the 5 opponents) + home edge
    maximum a posteriori:  prior mean of a player = what his box-score profile says, prior weight = 3500 possessions

A team is then the sum of the players expected to play, weighted by expected minutes: an absence changes the rating at once.
The team fit (offence, defence, pace of 30 teams) catches what the players do not explain and gives the pace.
"""
from __future__ import annotations

from typing import Any, Callable

import numpy as np
import pandas as pd
import scipy.linalg as sl
import scipy.sparse as sp

from .common import CODES

HALF_LIFE = 365.0            # days, players
PRIOR_WEIGHT = 3500.0        # possessions
GARBAGE = 0.2                # weight of garbage time
LUCK = 0.5                   # share of the made/missed threes that counts as skill; the rest is replaced by the average
LEAGUE_HL = 40.0
MIN_WEIGHT = 30.0            # fading possessions below which a player keeps his prior
THREE_PCT = 0.36

# ---------------------------------------------------------------- box-score profile
PROFILE_STATS = ["pts", "fga", "fta", "fg3a", "fg3m", "oreb", "dreb", "ast", "stl", "blk", "tov", "pf"]
PROFILE = PROFILE_STATS + ["um", "um2", "st", "guard", "center", "exp"]


def profile(f: pd.DataFrame | dict[str, Any]) -> np.ndarray:
    """Box-score profile of players from their features in the book (players x PROFILE)."""
    g = lambda c: np.asarray(f[c], dtype=float)  # noqa: E731
    cols = [0.6 * g("r120_" + c) + 0.4 * g("r500_" + c) for c in PROFILE_STATS]
    um = g("um")
    cols += [um / 10, (um / 10) ** 2 / 4, g("st30"), (g("pos") == 0) * 1.0, (g("pos") == 2) * 1.0, np.minimum(g("cg"), 200) / 100]
    return np.nan_to_num(np.stack(cols, 1)).astype("float32")


def stint_values(s: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(weight, points without luck, home sign) of the stints."""
    w = np.where(s.garbage, GARBAGE, 1.0)
    pts = s.pts.to_numpy(float) - (1 - LUCK) * 3 * (s.fg3m.to_numpy(float) - THREE_PCT * s.fg3a.to_numpy(float))
    return s.n.to_numpy(float) * w, pts * w, s.hf.to_numpy(float)


class PlayerIndex:
    """NBA ids <-> columns of the player fit."""

    def __init__(self, stints: pd.DataFrame):
        cols = [f"{x}{i}" for x in "od" for i in range(5)]
        self.ids = np.unique(stints[cols].to_numpy())
        self.n = len(self.ids)
        self.off = np.stack([np.searchsorted(self.ids, stints[f"o{i}"].to_numpy()) for i in range(5)], 1)
        self.dfn = np.stack([np.searchsorted(self.ids, stints[f"d{i}"].to_numpy()) for i in range(5)], 1)

    def of(self, nid: Any) -> np.ndarray:
        """Columns of NBA ids, -1 when unknown."""
        x = pd.to_numeric(pd.Series(np.asarray(nid)), errors="coerce").fillna(-1).to_numpy("int64")
        j = np.clip(np.searchsorted(self.ids, x), 0, self.n - 1)
        return np.where(self.ids[j] == x, j, -1)


class ProfileFit:
    """How much each box-score rate is worth in points per possession, fitted directly on possessions."""

    def __init__(self, stints: pd.DataFrame, index: PlayerIndex, rows: pd.DataFrame, z: np.ndarray):
        """rows: gid and column of the player fit ("col") of every player game, aligned with the profiles z."""
        n, k = index.n, z.shape[1]
        code = rows.gid.to_numpy("int64") * (n + 1) + rows.col.to_numpy("int64")
        order = np.argsort(code)
        ok = rows.col.to_numpy() >= 0
        code = np.where(ok, code, -1)
        order = np.argsort(code, kind="stable")
        sorted_code = code[order]
        mean = z[ok].mean(0)
        table = np.vstack([z, mean[None]])

        def total(columns: np.ndarray) -> np.ndarray:
            out = np.zeros((len(stints), k), "float32")
            g = stints.gid.to_numpy("int64")
            for i in range(5):
                want = g * (n + 1) + columns[:, i]
                j = np.clip(np.searchsorted(sorted_code, want), 0, len(sorted_code) - 1)
                out += table[np.where(sorted_code[j] == want, order[j], len(z))]
            return out
        self.x = np.concatenate([total(index.off), total(index.dfn), stints.hf.to_numpy("float32")[:, None], np.ones((len(stints), 1), "float32")], 1)
        w = np.where(stints.garbage, GARBAGE, 1.0) * stints.n.to_numpy(float)
        y = stints.pts.to_numpy(float) / np.maximum(stints.n.to_numpy(float), 1)
        by = pd.DataFrame(dict(s=stints.season, p=stints.pts, n=stints.n)).groupby("s")[["p", "n"]].sum()
        self.w, self.y = w, y - stints.season.map(by.p / by.n).to_numpy()
        self.season, self.k = stints.season.to_numpy(), k

    def coefficients(self, first: int, last: int, ridge: float = 2000.0) -> np.ndarray:
        """Offence, defence, home edge; from the seasons first..last."""
        m = (self.season >= first) & (self.season <= last)
        x, w, y = self.x[m].astype(float), self.w[m], self.y[m]
        c = x.mean(0)
        c[-2:] = 0
        x -= c
        scale = np.sqrt((w[:, None] * x ** 2).sum(0) / w.sum())
        scale[scale == 0] = 1
        x /= scale
        a = (x * w[:, None]).T @ x + np.eye(x.shape[1]) * ridge
        return (np.linalg.solve(a, (x * w[:, None]).T @ y) / scale)[:-1]


def prior_vector(coef: np.ndarray, z: np.ndarray, cols: np.ndarray, weight: np.ndarray, n: int) -> np.ndarray:
    """Prior means for the player fit: 0 = the average player on court. weight: usual minutes of recently active players."""
    k = z.shape[1]
    off, dfn = z @ coef[:k], z @ coef[k:2 * k]
    t = max(weight.sum(), 1e-9)
    m = np.zeros(2 * n + 1)
    m[cols], m[n + cols] = off - (off * weight).sum() / t, dfn - (dfn * weight).sum() / t
    m[-1] = coef[-1]
    return m


# ---------------------------------------------------------------- joint fit of the players
class PlayerFit:
    """Time-weighted normal equations. Old rows are not faded one by one: new rows get a growing weight instead."""

    def __init__(self, n: int):
        self.n, self.d = n, 2 * n + 1
        self.m, self.b = np.zeros((self.d, self.d)), np.zeros(self.d)
        self.zero: int | None = None
        self.pts = self.pos = 0.0
        self.last: int | None = None

    def base(self) -> float:
        """League average, points per possession."""
        return self.pts / self.pos if self.pos else 1.08

    def add(self, day: int, off: np.ndarray, dfn: np.ndarray, hf: np.ndarray, n: np.ndarray, pts: np.ndarray) -> None:
        self.zero = day if self.zero is None else self.zero
        if self.last is not None:
            f = 0.5 ** ((day - self.last) / LEAGUE_HL)
            self.pts *= f
            self.pos *= f
        self.last = day
        ok = n > 0
        off, dfn, hf, n, pts = off[ok], dfn[ok], hf[ok], n[ok], pts[ok]
        if not len(n):
            return
        y = pts / n - self.base()
        w = n * 2.0 ** ((day - self.zero) / HALF_LIFE)
        r = len(n)
        ci = np.c_[off, dfn + self.n, np.full(r, 2 * self.n)].ravel()
        x = sp.csr_matrix((np.c_[np.ones((r, 10)), hf].ravel(), (np.repeat(np.arange(r), 11), ci)), shape=(r, self.d))
        u = np.unique(ci)
        x = x[:, u]
        xw = x.multiply(w[:, None]).tocsr()
        self.m[np.ix_(u, u)] += (xw.T @ x).toarray()
        self.b[u] += xw.T @ y
        self.pts += pts.sum()
        self.pos += n.sum()

    def solve(self, day: int, prior: np.ndarray) -> np.ndarray:
        """Ratings per possession: offence of all players, defence of all players, home edge last."""
        fade = 0.5 ** ((day - (self.zero or day)) / HALF_LIFE)
        dg = np.diag(self.m) * fade
        act = np.flatnonzero(dg > MIN_WEIGHT)
        act = np.r_[act[act != 2 * self.n], 2 * self.n]
        lam = np.full(len(act), PRIOR_WEIGHT)
        lam[-1] = 200.0
        a = self.m[np.ix_(act, act)] * fade
        a[np.diag_indices(len(act))] += lam
        c = sl.cho_factor(a, lower=True, overwrite_a=True, check_finite=False)
        r = prior.copy()
        r[act] = sl.cho_solve(c, self.b[act] * fade + lam * prior[act], check_finite=False)
        return r


def daily_ratings(stints: pd.DataFrame, index: PlayerIndex, prior_at: Callable[[int], np.ndarray], first_season: int,
                  days: np.ndarray) -> dict[int, np.ndarray]:
    """Ratings before each of `days` (sorted) from first_season on, from earlier games only."""
    n, pts, hf = stint_values(stints)
    day, season = stints.day.to_numpy(), stints.season.to_numpy()
    fit, out = PlayerFit(index.n), {}
    start = np.flatnonzero(np.r_[True, day[1:] != day[:-1]])
    blocks = dict(zip(day[start], zip(start, np.r_[start[1:], len(day)])))
    begin = day[np.searchsorted(season, first_season)] if (season >= first_season).any() else 10 ** 9
    for d in sorted(set(day[start]) | set(int(x) for x in days)):
        if d >= begin and d in days:
            out[int(d)] = fit.solve(int(d), prior_at(int(d))).astype("float32")
        if d in blocks:
            i, j = blocks[d]
            fit.add(int(d), index.off[i:j], index.dfn[i:j], hf[i:j], n[i:j], pts[i:j])
    return out


def current_fit(stints: pd.DataFrame, index: PlayerIndex) -> PlayerFit:
    """The fit with all finished games, for the live forecast."""
    n, pts, hf = stint_values(stints)
    day = stints.day.to_numpy()
    fit = PlayerFit(index.n)
    start = np.flatnonzero(np.r_[True, day[1:] != day[:-1]])
    for i, j in zip(start, np.r_[start[1:], len(day)]):
        fit.add(int(day[i]), index.off[i:j], index.dfn[i:j], hf[i:j], n[i:j], pts[i:j])
    return fit


# ---------------------------------------------------------------- joint fit of the teams
class TeamFit:
    """Offence, defence (points per 100 possessions) and pace of the 30 teams. New season: last ratings, pulled to the average."""
    HL, WEIGHT, CARRY = 70.0, 8.0, 0.75
    PACE_HL, PACE_WEIGHT, PACE_CARRY = 45.0, 6.0, 0.70

    def __init__(self) -> None:
        self.ix = {t: i for i, t in enumerate(CODES)}
        self.m, self.b = np.zeros((61, 61)), np.zeros(61)
        self.mp, self.bp = np.zeros((31, 31)), np.zeros(31)
        self.mu, self.mup = np.zeros(61), np.zeros(31)
        self.r, self.rp = np.zeros(61), np.zeros(31)
        self.base, self.pace = 108.0, 98.0
        self.w = self.s = self.wp = self.sp = 0.0
        self.season: int | None = None
        self.last: int | None = None

    def start_day(self, day: int, season: int) -> None:
        """Bring the fit to a day: fade old games and solve. Call before predicting or adding games of the day."""
        if season != self.season:
            if self.season is not None:
                self.mu = np.r_[self.r[:60] * self.CARRY, self.r[60]]
                self.mup = np.r_[self.rp[:30] * self.PACE_CARRY, self.rp[30]]
            for x in (self.m, self.b, self.mp, self.bp):
                x[:] = 0
            self.season = season
        elif self.last is not None:
            f = 0.5 ** ((day - self.last) / self.HL)
            self.m *= f
            self.b *= f
            f = 0.5 ** ((day - self.last) / self.PACE_HL)
            self.mp *= f
            self.bp *= f
        if self.last is not None:
            f = 0.5 ** ((day - self.last) / 30.0)
            self.w, self.s, self.wp, self.sp = self.w * f, self.s * f, self.wp * f, self.sp * f
        self.last = day
        self.base = (self.s + 108 * 20) / (self.w + 20) if self.w < 1 else self.s / self.w
        self.pace = (self.sp + 98 * 20) / (self.wp + 20) if self.wp < 1 else self.sp / self.wp
        lam = np.r_[np.full(60, self.WEIGHT), 50.0]
        self.r = np.linalg.solve(self.m + np.diag(lam), self.b + lam * self.mu)
        lam = np.r_[np.full(30, self.PACE_WEIGHT), 50.0]
        self.rp = np.linalg.solve(self.mp + np.diag(lam), self.bp + lam * self.mup)

    def predict(self, home: str, away: str, neutral: bool) -> tuple[float, float, float]:
        """(home points per 100, away points per 100, pace) from the teams' results only."""
        h, a, f = self.ix[home], self.ix[away], 0.0 if neutral else 1.0
        return (self.base + self.r[h] + self.r[30 + a] + f * self.r[60], self.base + self.r[a] + self.r[30 + h] - f * self.r[60],
                self.pace + self.rp[h] + self.rp[a])

    def add(self, home: str, away: str, neutral: bool, eff_h: float, eff_a: float, pace: float) -> None:
        h, a, f = self.ix[home], self.ix[away], 0.0 if neutral else 1.0
        for off, dfn, sign, y in ((h, 30 + a, f, eff_h), (a, 30 + h, -f, eff_a)):
            i, c = [off, dfn, 60], np.array([1.0, 1.0, sign])
            self.m[np.ix_(i, i)] += np.outer(c, c)
            self.b[i] += c * (y - self.base)
        i = [h, a]
        self.mp[np.ix_(i, i)] += 1
        self.bp[i] += pace - self.pace
        self._new = getattr(self, "_new", []) + [(eff_h + eff_a, pace)]

    def end_day(self) -> None:
        for e, p in getattr(self, "_new", []):
            self.w, self.s, self.wp, self.sp = self.w + 2, self.s + e, self.wp + 1, self.sp + p
        self._new = []


def game_rates(games: pd.DataFrame, stints: pd.DataFrame) -> pd.DataFrame:
    """Finished games with possessions, points per 100 and pace per 48 minutes."""
    t = stints.groupby(["gid", "off"])[["n", "pts"]].sum().reset_index()
    g = games[games.final].copy()
    for side in ("home", "away"):
        g = g.merge(t.rename(columns={"off": side, "n": "n_" + side, "pts": "p_" + side}), on=["gid", side], how="left")
    ot = np.clip(g.periods - 4, 0, None)
    g["ot"] = (48 + 5 * ot) / 48
    g["eff_h"], g["eff_a"] = g.p_home / g.n_home * 100, g.p_away / g.n_away * 100
    g["pace"] = (g.n_home + g.n_away) / 2 / g.ot
    # games without possessions yet: rates from the score and an average pace, so the team fit does not miss them
    lost = g.pace.isna()
    if lost.any():
        g.loc[lost, "pace"] = 98.5
        g.loc[lost, "eff_h"] = g.hs[lost] / (98.5 * g.ot[lost]) * 100
        g.loc[lost, "eff_a"] = g.as_[lost] / (98.5 * g.ot[lost]) * 100
    g["margin"], g["total48"] = g.hs - g.as_, (g.hs + g.as_) / g.ot
    return g.sort_values(["day", "gid"]).reset_index(drop=True)


def replay_teams(g: pd.DataFrame) -> tuple[pd.DataFrame, TeamFit]:
    """Team forecasts before every finished game, and the fit after the last one."""
    fit, out = TeamFit(), []
    for (season, day), x in g.groupby(["season", "day"], sort=True):
        fit.start_day(int(day), int(season))
        for r in x.itertuples():
            out.append((r.gid, *fit.predict(r.home, r.away, r.neutral), fit.base))
        for r in x.itertuples():
            fit.add(r.home, r.away, r.neutral, r.eff_h, r.eff_a, r.pace)
        fit.end_day()
    return pd.DataFrame(out, columns=["gid", "t_h", "t_a", "t_pace", "t_base"]), fit


def elo(g: pd.DataFrame, k: float = 20.0, home: float = 70.0, regress: float = 0.25) -> np.ndarray:
    """The usual public yardstick: Elo with margin of victory (rating difference before each game, home edge included)."""
    r: dict[str, float] = {}
    out, season = np.zeros(len(g)), None
    for i, x in enumerate(g.itertuples()):
        if x.season != season:
            r = {t: 1505 + (v - 1505) * (1 - regress) for t, v in r.items()}
            season = x.season
        rh, ra = r.get(x.home, 1505.0), r.get(x.away, 1505.0)
        diff = rh - ra + (0 if x.neutral else home)
        out[i] = diff
        won = x.margin > 0
        mult = (abs(x.margin) + 3) ** 0.8 / (7.5 + 0.006 * (diff if won else -diff))
        step = k * mult * ((1.0 if won else 0.0) - 1 / (1 + 10 ** (-diff / 400)))
        r[x.home], r[x.away] = rh + step, ra - step
    return out


__all__ = [n for n in dir() if not n.startswith("_") and n not in ("np", "pd", "sl", "sp", "STATS")]
