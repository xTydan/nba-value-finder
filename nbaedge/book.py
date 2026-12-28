"""The player book: everything known about players, teams and opponents before a given day.

Games are read in chronological order. `before` describes the players of the coming games from earlier games only, `after`
adds the results. The same code serves the training, the backtest and the live forecast, so the model never sees in training
something it would not have before a real game.

Corrected statistics (the idea taken from CS2EDGE): a number made against a weak opponent is worth less. Every count is divided
by what this opponent usually allows compared with what his opponents usually make, and by the league average of that time.
What remains is a rate relative to the league (1 = average) per possession on court. Rates are kept with four half-lives
(8, 30, 120, 500 days); a faster one is pulled towards the slower one, the slowest towards the average of the position, so a
few good games change little.
"""
from __future__ import annotations

import time
import warnings
from typing import Any

import numpy as np
import pandas as pd

from .common import CODES, LOG
from .history import STATS

IX = {c: i for i, c in enumerate(STATS)}
HL = np.array([8.0, 30.0, 120.0, 500.0])       # half-lives in days
H, K = len(HL), len(STATS)
R = 12                                          # recent games kept one by one
OPP_HL = 60.0                                   # half-life of what an opponent allows
LEAGUE_HL = 25.0
STEP = (350.0, 300.0, 250.0, 150.0)             # possessions of the slower rate mixed into the 500, 120, 30 and 8 day rate
OPP_GAMES = (10.0, 8.0)                         # average games mixed into the opponent factors (all players, one position)
CONTEXT = ("dem", "demp", "tusg", "treb", "tast")
DRESSED = 13                                    # players considered per team


def fill_minutes(minutes: np.ndarray, total: float) -> np.ndarray:
    """Move usual minutes on the logit scale until the team has `total` minutes: everybody moves, nobody passes 48."""
    m = np.clip(minutes, 0.3, 46.0) / 48.0
    z = np.log(m / (1 - m))
    lo, hi = -8.0, 8.0
    for _ in range(40):
        c = (lo + hi) / 2
        if (48 / (1 + np.exp(-(z + c)))).sum() < total:
            lo = c
        else:
            hi = c
    return 48 / (1 + np.exp(-(z + c)))


class Book:
    def __init__(self, pids: np.ndarray):
        self.pids = np.asarray(sorted(int(p) for p in pids))
        self.index = {int(p): i for i, p in enumerate(self.pids)}
        self.teams = {t: i for i, t in enumerate(CODES)}
        n, nt = len(self.pids), len(CODES)
        self.S = np.zeros((n, H, K))                                   # corrected counts
        self.M, self.N, self.P, self.G, self.ST = (np.zeros((n, H)) for _ in range(5))   # minutes, competitive minutes, possessions, games, starts
        self.C = np.zeros((n, H, len(CONTEXT)))                        # who he played with, weighted by minutes
        self.last = np.full(n, -9999.0)
        self.rm, self.rn, self.rs = (np.full((n, R), np.nan) for _ in range(3))          # last games: minutes, competitive minutes, started
        self.ap = np.full((n, 10), np.nan)                             # last team games in which he was available: played or not
        self.team = np.full(n, -1)
        self.pos = np.ones(n, int)
        self.sg, self.cg = np.zeros(n), np.zeros(n)                    # games this season, games since the start of the data
        self.season = -1
        self.tdays: list[list[int]] = [[] for _ in range(nt)]
        self.OA, self.OE = np.zeros((nt, 4, K)), np.zeros((nt, 4, K))  # made against a team, expected from those players
        self.OG, self.ol = np.zeros(nt), np.full(nt, -9999.0)
        self.LS, self.LP, self.ll = np.zeros(K), 0.0, None             # league totals (fading)
        self.PS, self.PP = np.zeros((3, K)), np.zeros(3)               # by position

    # ------------------------------------------------------------ building blocks
    def grow(self, pids: list[int]) -> None:
        """Room for players who are not in the history yet (new signings, rookies before their first game)."""
        new = [int(p) for p in pids if int(p) not in self.index]
        if not new:
            return
        k = len(new)
        for p in new:
            self.index[p] = len(self.index)
        self.pids = np.r_[self.pids, np.array(new, dtype="int64")]
        for name in ("S", "M", "N", "P", "G", "ST", "C"):
            a = getattr(self, name)
            setattr(self, name, np.concatenate([a, np.zeros((k, *a.shape[1:]))]))
        for name in ("rm", "rn", "rs", "ap"):
            a = getattr(self, name)
            setattr(self, name, np.concatenate([a, np.full((k, a.shape[1]), np.nan)]))
        self.last = np.r_[self.last, np.full(k, -9999.0)]
        self.team = np.r_[self.team, np.full(k, -1)]
        self.pos = np.r_[self.pos, np.ones(k, int)]
        self.sg, self.cg = np.r_[self.sg, np.zeros(k)], np.r_[self.cg, np.zeros(k)]

    def new_season(self, season: int) -> None:
        if season != self.season:
            self.season = season
            self.sg[:] = 0

    def league(self) -> np.ndarray:
        """League averages per possession on court."""
        return self.LS / max(self.LP, 1.0)

    def opponents(self, day: int) -> tuple[np.ndarray, np.ndarray]:
        """How much of each statistic a team allows compared with an average team: all players (teams x stats) and by position."""
        d = 0.5 ** (np.clip(day - self.ol, 0, None) / OPP_HL)[:, None, None]
        made, expected = self.OA * d, self.OE * d
        game = expected[:, 3].sum(0) / max((self.OG * d[:, 0, 0]).sum(), 1e-9)      # an average team game
        with np.errstate(all="ignore"):
            fa = (made[:, 3] + OPP_GAMES[0] * game) / (expected[:, 3] + OPP_GAMES[0] * game)
            fa = np.where(np.isfinite(fa), fa, 1.0)
            k = OPP_GAMES[1] * game[None, None, :]
            fp = (made[:, :3] + k * fa[:, None]) / (expected[:, :3] + k)
            fp = np.where(np.isfinite(fp), fp, 1.0)
        return fa, fp

    def _rates(self, idx: np.ndarray, day: int) -> tuple[np.ndarray, dict[str, np.ndarray]]:
        d = 0.5 ** (np.clip(day - self.last[idx], 0, None)[:, None] / HL)
        q = {k: getattr(self, k)[idx] * d for k in ("M", "N", "P", "G", "ST")}
        s = self.S[idx] * d[:, :, None]
        q["C"] = self.C[idx] * d[:, :, None]
        by_pos = np.where(self.PP[:, None] > 2000, self.PS / np.maximum(self.PP, 1.0)[:, None], 1.0)
        up = by_pos[self.pos[idx]]
        r = np.zeros_like(s)
        for j, k in zip((3, 2, 1, 0), STEP):
            r[:, j] = (s[:, j] + k * up) / (q["P"][:, j, None] + k)
            up = r[:, j]
        return r, q

    @staticmethod
    def _usual(q: dict[str, np.ndarray]) -> np.ndarray:
        """Usual minutes when he plays: the 30-day average pulled towards the 120-day and the 500-day one."""
        m = (q["N"][:, 3] + 24.0) / (q["G"][:, 3] + 2.0)
        m = (q["N"][:, 2] + 2.0 * m) / (q["G"][:, 2] + 2.0)
        return (q["N"][:, 1] + 1.2 * m) / (q["G"][:, 1] + 1.2)

    def _share(self, a: np.ndarray) -> np.ndarray:
        """Share of the last team games in which he played when available (0.6 when nothing is known)."""
        k = np.isfinite(a)
        return (np.where(k, a, 0).sum(1) + 0.6) / (k.sum(1) + 1.0)

    def expected_role(self, idx: np.ndarray, team: np.ndarray, day: int) -> np.ndarray:
        """Rough minutes including the chance of not being used; orders the bench and picks the players of the rotation."""
        _, q = self._rates(idx, day)
        same = self.team[idx] == team
        ap = np.where(same[:, None], self.ap[idx], np.nan)
        return self._usual(q) * np.where(same, 0.15 + 0.85 * self._share(ap[:, :5]), 0.55)

    # ------------------------------------------------------------ before a game
    def before(self, d: dict[str, np.ndarray], day: int, extra_days: dict[int, list[int]] | None = None) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
        """Features of the players of coming games.

        d: equal-length arrays pid (index in the book), team, opp, pos, unit. One unit = one team in one line-up scenario.
        extra_days: days of games a team plays before `day` that have no result yet (matters for rest)."""
        idx, unit = d["pid"], d["unit"]
        self.pos[idx] = d["pos"]
        n = len(idx)
        league = self.league()
        r, q = self._rates(idx, day)
        fa, fp = self.opponents(day)
        same = self.team[idx] == d["team"]
        ap = np.where(same[:, None], self.ap[idx], np.nan)
        ap5, ap10 = self._share(ap[:, :5]), self._share(ap)
        um = self._usual(q)
        ume = um * np.where(same, 0.15 + 0.85 * ap5, 0.55)
        r2 = r[:, 2] * league
        usg = r2[:, IX["fga"]] + 0.44 * r2[:, IX["fta"]] + r2[:, IX["tov"]]
        mates = {2: usg, 3: r2[:, IX["oreb"]] + r2[:, IX["dreb"]], 4: r2[:, IX["ast"]]}
        base, rank, rankp, miss, tn, g7 = (np.zeros(n) for _ in range(6))
        rest = np.full(n, 5.0)
        ctx = np.zeros((n, len(CONTEXT)))
        pos = self.pos[idx]
        order = np.argsort(unit, kind="stable")
        cut = np.flatnonzero(np.r_[True, unit[order][1:] != unit[order][:-1]])
        for a, b in zip(cut, np.r_[cut[1:], n]):
            w = order[a:b]
            t = int(d["team"][w[0]])
            e, ps = ume[w], pos[w]
            mm = fill_minutes(e, 240.0)
            base[w] = mm
            others = np.maximum(mm.sum() - mm, 1e-6)
            by_pos = np.array([e[ps == p].sum() for p in range(3)])
            ctx[w, 0] = e.sum() - e
            ctx[w, 1] = by_pos[ps] - e
            for j, v in mates.items():
                x = mm * v[w]
                ctx[w, j] = (x.sum() - x) / others
            rank[w] = (-e).argsort(kind="stable").argsort(kind="stable") + 1
            for p in range(3):
                x = w[ps == p]
                rankp[x] = (-ume[x]).argsort(kind="stable").argsort(kind="stable") + 1
            days = [x for x in self.tdays[t] if x < day] + sorted(x for x in (extra_days or {}).get(t, []) if x < day)
            rest[w] = min(day - days[-1], 10) if days else 10
            g7[w] = sum(day - x <= 7 for x in days[-5:])
            past = np.array(self.tdays[t][-60:]) if self.tdays[t] else np.zeros(0)
            miss[w] = [(past > self.last[i]).sum() if self.last[i] > -9000 and self.team[i] == t else -1 for i in idx[w]]
            tn[w] = len(w)
        m = q["M"][:, 1:3]
        usual = np.where(m[:, :, None] > 1, q["C"][:, 1:3] / np.maximum(m[:, :, None], 1e-9), ctx[:, None, :])
        known = (m / (m + 60.0))[:, :, None]
        usual = known * usual + (1 - known) * ctx[:, None, :]
        rm, rn, rs = self.rm[idx], self.rn[idx], self.rs[idx]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            f = dict(um=um, ume=ume, base=base, ap5=ap5, ap10=ap10, m1=rm[:, 0], n1=rn[:, 0], n2=rn[:, 1], n3=rn[:, 2],
                     nm3=np.nanmean(rn[:, :3], 1), nm5=np.nanmean(rn[:, :5], 1), nm10=np.nanmean(rn[:, :10], 1),
                     mean5=np.nanmean(rm[:, :5], 1), mean10=np.nanmean(rm[:, :10], 1), sd10=np.nanstd(rn[:, :10], 1),
                     max10=np.nanmax(rn[:, :10], 1), min5=np.nanmin(rn[:, :5], 1), s1=rs[:, 0], s3=np.nanmean(rs[:, :3], 1),
                     s10=np.nanmean(rs[:, :10], 1))
        for j, h in enumerate(HL):
            f[f"mg{int(h)}"] = q["N"][:, j] / np.maximum(q["G"][:, j], 1e-6)
            f[f"gw{int(h)}"] = q["G"][:, j]
        f["mt30"] = q["M"][:, 1] / np.maximum(q["G"][:, 1], 1e-6)
        f["st30"] = q["ST"][:, 1] / np.maximum(q["G"][:, 1], 1e-6)
        f.update(ago=np.clip(day - self.last[idx], 0, 400), miss=miss, rest=rest, g7=g7, rank=rank, rankp=rankp, teamn=tn, sg=self.sg[idx],
                 cg=np.minimum(self.cg[idx], 300), same=same * 1.0, pos=pos * 1.0)
        for j, c in enumerate(CONTEXT):
            f[c] = ctx[:, j]
            f[c + "_d30"] = ctx[:, j] - usual[:, 0, j]
            f[c + "_d120"] = ctx[:, j] - usual[:, 1, j]
        f["usg"] = usg
        for k, c in enumerate(STATS):
            for j, h in enumerate(HL):
                f[f"r{int(h)}_{c}"] = r[:, j, k] * league[k]
            f["fa_" + c] = fa[d["opp"], k]
            f["fp_" + c] = fp[d["opp"], pos, k]
        return f, dict(rate=r[:, 2], league=league, ctx=ctx, fa=fa)

    # ------------------------------------------------------------ after a game
    def after(self, d: dict[str, np.ndarray], day: int, x: dict[str, Any], y: dict[str, np.ndarray]) -> None:
        """Add the results of a day. y: cnt (players x statistics), mm, nm, po, started, played."""
        idx, pl = d["pid"], y["played"]
        league, fa = x["league"], x["fa"]
        warm = self.LP > 50000                          # corrections start once the averages mean something
        i, op, po, cnt = idx[pl], d["opp"][pl], y["po"][pl], y["cnt"][pl]
        ps = self.pos[i]
        if warm:
            expected = po[:, None] * x["rate"][pl] * league
            for t in np.unique(op):
                w = op == t
                fade = 0.5 ** ((day - self.ol[t]) / OPP_HL) if self.ol[t] > -9000 else 0.0
                self.OA[t] *= fade
                self.OE[t] *= fade
                self.OG[t] = self.OG[t] * fade + 1
                self.ol[t] = day
                self.OA[t, 3] += cnt[w].sum(0)
                self.OE[t, 3] += expected[w].sum(0)
                for p in range(3):
                    v = w & (ps == p)
                    self.OA[t, p] += cnt[v].sum(0)
                    self.OE[t, p] += expected[v].sum(0)
        fade = 0.5 ** (np.clip(day - self.last[i], 0, None)[:, None] / HL)
        fade[self.last[i] < -9000] = 0
        for a in (self.M, self.N, self.P, self.G, self.ST):
            a[i] *= fade
        self.S[i] *= fade[:, :, None]
        self.C[i] *= fade[:, :, None]
        mm, nm, st = y["mm"][pl], y["nm"][pl], y["started"][pl]
        if warm:
            corrected = cnt / (np.where(fa[op] > 0, fa[op], 1.0) * np.where(league > 0, league, 1.0))
        else:
            corrected = cnt / np.where(cnt.sum(0) > 0, cnt.sum(0) / max(po.sum(), 1e-9), 1.0)
        self.S[i] += corrected[:, None, :]
        self.M[i] += mm[:, None]
        self.N[i] += nm[:, None]
        self.P[i] += po[:, None]
        self.G[i] += 1
        self.ST[i] += st[:, None]
        self.C[i] += (mm[:, None] * x["ctx"][pl])[:, None, :]
        for a, v in ((self.rm, mm), (self.rn, nm), (self.rs, st)):
            a[i, 1:] = a[i, :-1]
            a[i, 0] = v
        self.last[i] = day
        self.sg[i] += 1
        self.cg[i] += 1
        moved = self.team[idx] != d["team"]
        self.ap[idx[moved]] = np.nan
        self.team[idx] = d["team"]
        self.ap[idx, 1:] = self.ap[idx, :-1]
        self.ap[idx, 0] = pl * 1.0
        for t in np.unique(d["team"]):
            self.tdays[t].append(day)
        fade_l = 0.5 ** ((day - self.ll) / LEAGUE_HL) if self.ll is not None else 1.0
        self.LS = self.LS * fade_l + cnt.sum(0)
        self.LP = self.LP * fade_l + po.sum()
        self.ll = day
        self.PS *= 0.9985
        self.PP *= 0.9985
        for p in range(3):
            w = ps == p
            self.PS[p] += corrected[w].sum(0)
            self.PP[p] += po[w].sum()


# columns of the season tables -> arrays for the book
def day_arrays(a: pd.DataFrame, book: Book) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    team = a.team.map(book.teams).to_numpy(int)
    d = dict(pid=a.pid.map(book.index).to_numpy(int), team=team, opp=a.opp.map(book.teams).to_numpy(int), pos=a.pos.to_numpy(int), unit=team)
    y = dict(cnt=a[STATS].to_numpy(float), mm=a.mm.to_numpy(float), nm=a.nm.to_numpy(float), po=a.po.to_numpy(float),
             started=a.starter.to_numpy(float), played=a.played.to_numpy(bool))
    return d, y


def replay(players: pd.DataFrame, columns: list[str] | None = None, features: bool = True) -> tuple[pd.DataFrame, pd.DataFrame | None, Book]:
    """Read all finished games in order. Returns the rows of available players, their features before each game and the book.
    `columns`: only these features are kept (all when None); features=False keeps none, for the live forecast."""
    a = players[players.avail].reset_index(drop=True)
    book = Book(a.pid.unique())
    d, y = day_arrays(a, book)
    season, day = a.season.to_numpy(), a.day.to_numpy()
    start = np.flatnonzero(np.r_[True, day[1:] != day[:-1]])
    out, names, t0 = [], columns, time.time()
    for i, j in zip(start, np.r_[start[1:], len(day)]):
        w = slice(i, j)
        book.new_season(int(season[i]))
        dd = {k: v[w] for k, v in d.items()}
        f, x = book.before(dd, int(day[i]))
        names = names or list(f)
        if features:
            out.append(np.stack([f[c] for c in names], 1).astype("float32"))
        book.after(dd, int(day[i]), x, {k: v[w] for k, v in y.items()})
    LOG.info("Player book: %s days, %s player games, %.1f s", len(start), len(a), time.time() - t0)
    return a, pd.DataFrame(np.vstack(out), columns=names) if features else None, book
