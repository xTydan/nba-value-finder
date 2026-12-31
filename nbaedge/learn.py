"""Training and backtest: python -m nbaedge.learn

Everything is learned forward in time. A season is forecast only by models fitted on the seasons before it; those forecasts
are what the next stage learns from and what the report is made of. At the end the same models are fitted once more on all
games and saved to models/ for the live run.

    player book -> minutes (1) -> player ratings -> margin, total, pace -> minutes (2) -> statistics -> distributions
"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.special import ndtr

from . import MODEL_VERSION, forecast as fc, shapes
from .book import replay
from .common import DATA, LOG, MODELS, clean, iso, read_json, utcnow, write_json
from .history import load
from .ratings import PlayerIndex, ProfileFit, daily_ratings, elo, game_rates, prior_vector, profile, replay_teams

FIRST_RATED = 2019                  # first season with walk-forward player ratings
FIRST_TESTED = 2020                 # first season in the report
RECENT = 2025                       # the newest seasons are also reported on their own
SEED = 7
MIN_PAR = dict(objective="l2", learning_rate=0.03, num_leaves=63, min_data_in_leaf=100, feature_fraction=0.5, bagging_fraction=0.7,
               bagging_freq=1, lambda_l2=5, verbosity=-1, seed=SEED, deterministic=True, force_row_wise=True)
PLAY_PAR = {**MIN_PAR, "objective": "binary", "num_leaves": 31, "min_data_in_leaf": 200}
STAT_PAR = dict(objective="poisson", learning_rate=0.03, num_leaves=31, min_data_in_leaf=400, feature_fraction=0.4, bagging_fraction=0.7,
                bagging_freq=1, lambda_l2=20, verbosity=-1, seed=SEED, deterministic=True, force_row_wise=True)
MIN_ROUNDS, PLAY_ROUNDS, STAT_ROUNDS = 300, 250, 300
SHAPE_ROWS = 60000
PROPS_WEIGHT = 0.35                 # model's part next to a bookmaker's line: on 2,211 archived lines 0.25 to 0.5 did equally well, so the careful end
TOTAL_WEIGHT = 0.35                 # no closing totals to fit it on: as cautious as the margin


def boost(par: dict[str, Any], x: pd.DataFrame, y: np.ndarray, rounds: int, start: np.ndarray | None = None) -> lgb.Booster:
    return lgb.train(par, lgb.Dataset(x, y, init_score=start, free_raw_data=True), rounds)


def log_loss(p: np.ndarray, y: np.ndarray) -> float:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 0.002, 0.998)
    return np.log(p / (1 - p))


def blend(model: np.ndarray, market: np.ndarray, w: float) -> np.ndarray:
    return 1 / (1 + np.exp(-(w * logit(model) + (1 - w) * logit(market))))


class Trainer:
    def __init__(self, last: int | None = None) -> None:
        self.games, players, self.stints = load(last=last)
        self.a, self.f, self.book = replay(players)
        a, f = self.a, self.f
        f["playoff"] = (a.stype == 3).to_numpy("float32")
        f["b2b"] = (f.rest == 1).astype("float32")
        f["home"] = a.home_f.to_numpy("float32")
        self.season, self.played, self.mm = a.season.to_numpy(), a.played.to_numpy(bool), a.mm.to_numpy(float)
        self.unit = pd.factorize(a.gid.astype(str) + a.team)[0]
        self.last = int(self.season.max())
        self.g = game_rates(self.games, self.stints)
        teams, _ = replay_teams(self.g)
        self.g = self.g.merge(teams, on="gid")
        self.params: dict[str, Any] = {}

    # ------------------------------------------------------------ minutes
    def minutes(self, second: bool) -> None:
        names, tag = (fc.MINUTES2, "2") if second else (fc.MINUTES1, "1")
        pmin, pplay = (np.full(len(self.a), np.nan) for _ in range(2))
        for s in range(2018, self.last + 1):
            tr, te = self.season < s, self.season == s
            pmin[te] = boost(MIN_PAR, self.f.loc[tr & self.played, names], self.mm[tr & self.played], MIN_ROUNDS).predict(self.f.loc[te, names])
            pplay[te] = boost(PLAY_PAR, self.f.loc[tr, names], self.played[tr] * 1, PLAY_ROUNDS).predict(self.f.loc[te, names])
        if second:
            ok = np.isfinite(pmin)
            pmin[ok] = fc.even_out(pmin[ok], pplay[ok], self.unit[ok])
        self.f["pmin"], self.f["pplay"] = pmin, pplay
        fc.save_booster(boost(MIN_PAR, self.f.loc[self.played, names], self.mm[self.played], MIN_ROUNDS), "minutes" + tag, self.out)
        fc.save_booster(boost(PLAY_PAR, self.f[names], self.played * 1, PLAY_ROUNDS), "play" + tag, self.out)
        w = self.played & (self.season >= FIRST_TESTED)
        LOG.info("Minutes %s: RMSE %.3f", tag, np.sqrt(((pmin - self.mm)[w] ** 2).mean()))

    # ------------------------------------------------------------ player ratings and team strength
    def strengths(self) -> None:
        a = self.a
        index = PlayerIndex(self.stints)
        z = profile(self.f)
        col = index.of(a.nid)
        fit = ProfileFit(self.stints, index, pd.DataFrame(dict(gid=a.gid, col=col)), z)
        coef = {s: fit.coefficients(2017, s - 1) for s in range(FIRST_RATED, self.last + 1)}
        self.params["profile"] = [clean(x, 6) for x in fit.coefficients(2017, self.last)]
        del fit
        day, um = a.day.to_numpy(), self.f.um.to_numpy(float)
        state = dict(row=np.full(index.n, -1), day=np.full(index.n, -9999), i=0)

        def prior_at(d: int) -> np.ndarray:
            j = np.searchsorted(day, d, side="right")          # profiles are pre-game values, so the day's own rows are allowed
            w = np.arange(state["i"], j)
            w = w[col[w] >= 0]
            state["row"][col[w]], state["day"][col[w]], state["i"] = w, day[w], j
            k = np.flatnonzero(state["row"] >= 0)
            rows = state["row"][k]
            return prior_vector(coef[int(self.season[j - 1])], z[rows], k, um[rows] * (state["day"][k] > d - 40), index.n)
        days = np.unique(day[self.season >= FIRST_RATED])
        t = time.time()
        rating = daily_ratings(self.stints, index, prior_at, FIRST_RATED, days)
        LOG.info("Player ratings of %s days: %.0f s", len(rating), time.time() - t)
        off, dfn = np.zeros(len(a)), np.zeros(len(a))
        for d in days:
            i, j = np.searchsorted(day, d), np.searchsorted(day, d, side="right")
            c = col[i:j]
            off[i:j], dfn[i:j] = np.where(c >= 0, rating[d][c], 0), np.where(c >= 0, rating[d][index.n + c], 0)
        w = np.nan_to_num((self.f.pmin * self.f.pplay).to_numpy(float))
        o, dd = fc.unit_strength(off, dfn, w, self.unit)
        first = pd.Series(np.arange(len(a))).groupby(self.unit).first()
        u = pd.DataFrame(dict(gid=a.gid.to_numpy()[first], team=a.team.to_numpy()[first], o=o, d=dd, b2b=self.f.b2b.to_numpy()[first]))
        g = self.g
        for side, s in (("home", "h"), ("away", "a")):
            g = g.merge(u.rename(columns={"team": side, "o": "o_" + s, "d": "d_" + s, "b2b": "b2b_" + s}), on=["gid", side], how="left")
        g["po"], g["alt"] = (g.stype == 3) * 1.0, (g.home.isin(["DEN", "UTA"]) & ~g.neutral) * 1.0
        x = fc.game_inputs(g.o_h, g.d_h, g.o_a, g.d_a, {k: g[k] for k in ("t_h", "t_a", "t_pace", "t_base")}, g.b2b_h, g.b2b_a, g.neutral, g["alt"], g.po)
        for k, v in x.items():
            g[k] = np.asarray(v, float)
        self.g = g[(g.season >= FIRST_RATED) & g.xp.notna()].reset_index(drop=True)
        self.opponents(w)

    def opponents(self, w: np.ndarray) -> None:
        """What the expected line-up of the opponent does per possession."""
        a = self.a
        total = np.maximum(np.bincount(self.unit, w), 1e-9)
        key = pd.DataFrame(dict(gid=a.gid, team=a.team, unit=self.unit)).drop_duplicates("unit")
        opp = pd.DataFrame(dict(gid=a.gid, team=a.opp)).merge(key, on=["gid", "team"], how="left").unit
        for c in fc.OPP_LINEUP:
            v = np.bincount(self.unit, w * self.f["r120_" + c].to_numpy(float)) / total
            self.f["ol_" + c] = np.where(opp.notna(), v[opp.fillna(0).astype(int)], np.nan).astype("float32")

    # ------------------------------------------------------------ games
    def _walk(self, names: list[str], target: str) -> tuple[np.ndarray, list[float], float]:
        g, out = self.g, np.full(len(self.g), np.nan)

        def ols(m: np.ndarray) -> np.ndarray:
            return np.linalg.lstsq(np.c_[np.ones(m.sum()), g.loc[m, names]], g.loc[m, target], rcond=None)[0]
        for s in range(FIRST_RATED, self.last + 1):
            tr = (g.season < s) if s > FIRST_RATED else (g.season == s)          # 2019 has no season before it: only used for training
            b, te = ols(tr.to_numpy()), (g.season == s).to_numpy()
            out[te] = np.c_[np.ones(te.sum()), g.loc[te, names]] @ b
        final = ols(np.ones(len(g), bool))
        test = (g.season >= FIRST_TESTED).to_numpy()
        return out, [clean(x, 5) for x in final], float(np.std((g[target] - out)[test]))

    def game_model(self) -> None:
        g = self.g
        g["f_margin"], margin, sd_m = self._walk(fc.MARGIN, "margin")
        g["f_total"], total, sd_t = self._walk(fc.TOTAL, "total48")
        g["f_pace"], pace, _ = self._walk(fc.PACE, "pace")
        ot = g.ot > 1
        by = pd.cut(g.f_margin.abs(), [0, 2, 4, 6, 9, 30])
        rate, mid = ot.groupby(by, observed=True).mean(), g.f_margin.abs().groupby(by, observed=True).mean()
        slope, start = np.polyfit(mid, np.log(np.maximum(rate, 0.005)), 1, w=np.sqrt(by.value_counts().reindex(rate.index)))
        extra = ((g.hs + g.as_) - g.f_total)[ot]
        t = (g.season >= FIRST_TESTED) & ~ot
        one = np.r_[(g.hs - (g.f_total + g.f_margin) / 2)[t], (g.as_ - (g.f_total - g.f_margin) / 2)[t]]
        # chance to win by season from the spread of earlier seasons only; the spread of all tested seasons for the live forecast
        g["p"] = np.nan
        for s in range(FIRST_TESTED, self.last + 1):
            tr, te = (g.season < s).to_numpy(), (g.season == s).to_numpy()
            slope = fc.fit_margin(g.f_margin[tr].to_numpy(), g.margin[tr].to_numpy())["slope"][0]
            g.loc[te, "p"] = ndtr(slope * g.f_margin[te])
        old = (g.season >= FIRST_TESTED).to_numpy()
        shape = fc.fit_margin(g.f_margin[old].to_numpy(), g.margin[old].to_numpy())
        self.params["game"] = dict(margin=margin, total=total, pace=pace, margin_shape=shape, sd_margin=round(sd_m, 3), sd_total=round(sd_t, 3), sd_team=round(float(np.std(one)), 3), ot_a=round(float(np.exp(start)), 4),
                                   ot_b=round(float(max(0.0, -slope)), 4), ot_points=round(float(extra.mean()), 2),
                                   ot_sd=round(float(np.sqrt(max(1.0, extra.var() - sd_t ** 2))), 2))
        m = self.a[["gid", "home_f"]].merge(g[["gid", "f_margin", "f_total", "f_pace"]], on="gid", how="left")
        fc.add_game(self.f, m.f_margin.to_numpy() * np.where(m.home_f == 1, 1, -1), m.f_total.to_numpy(), m.f_pace.to_numpy())
        LOG.info("Games: margin sd %.2f, total sd %.2f, %s", sd_m, sd_t, self.params["game"])

    # ------------------------------------------------------------ statistics
    def statistics(self) -> None:
        f, tr_all = self.f, self.played & (self.season >= FIRST_RATED)
        first = fc.structural(f)
        self.mu: dict[str, np.ndarray] = {}
        self.params["stats"] = {}
        for stat in fc.STATS:
            t, y, m, names = time.time(), fc.actual(self.a, stat), first[stat], fc.stat_features(stat)
            mu = np.full(len(y), np.nan)
            for s in range(FIRST_TESTED, self.last + 1):
                tr, te = tr_all & (self.season < s), self.season == s
                k = y[tr].sum() / m[tr].sum()
                mu[te] = np.exp(boost(STAT_PAR, f.loc[tr, names], y[tr], STAT_ROUNDS, np.log(m[tr] * k)).predict(f.loc[te, names], raw_score=True)) * m[te] * k
            k = float(y[tr_all].sum() / m[tr_all].sum())
            fc.save_booster(boost(STAT_PAR, f.loc[tr_all, names], y[tr_all], STAT_ROUNDS, np.log(m[tr_all] * k)), "stat_" + stat, self.out)
            self.mu[stat] = mu
            coef = self.shape_of(stat, y, mu, self.last)
            self.params["stats"][stat] = dict(scale=round(k, 5), shape=[clean(x, 5) for x in coef])
            LOG.info("%s: RMSE %.4f (%.0f s)", stat, np.sqrt(((mu - y)[self.tested(12)] ** 2).mean()), time.time() - t)

    def tested(self, minutes: float) -> np.ndarray:
        return self.played & (self.season >= FIRST_TESTED) & (self.f.pmin.to_numpy() >= minutes)

    def shape_of(self, stat: str, y: np.ndarray, mu: np.ndarray, last: int) -> np.ndarray:
        """Spread of a statistic, fitted on out-of-sample forecasts up to a season."""
        ok = np.flatnonzero(self.played & (self.season >= FIRST_TESTED) & (self.season <= last) & (mu > 0.02))
        ok = np.sort(np.random.default_rng(SEED).choice(ok, min(SHAPE_ROWS, len(ok)), replace=False))
        return shapes.fit(stat, self.f.iloc[ok], mu[ok], y[ok])

    # ------------------------------------------------------------ report
    def report(self) -> dict[str, Any]:
        g = self.g[self.g.season >= FIRST_TESTED].copy()
        full = self.g.copy()
        full["elo"] = pd.Series(elo(game_rates(self.games, self.stints)), game_rates(self.games, self.stints).gid).reindex(full.gid).to_numpy()
        g["elo_p"] = 1 / (1 + 10 ** (-full.set_index("gid").elo.reindex(g.gid).to_numpy() / 400))
        spreads = closing_spreads()
        g["line"] = g.gid.map(spreads)
        g["market_p"] = ndtr(g.line / 12.5)
        y = (g.margin > 0).to_numpy(float)

        def scores(p: pd.Series, m: np.ndarray) -> dict[str, Any]:
            q, z = p.to_numpy()[m], y[m]
            return dict(games=int(m.sum()), accuracy=clean(((q >= 0.5) == (z == 1)).mean()), log_loss=clean(log_loss(q, z)), brier=clean(((q - z) ** 2).mean()))
        out: dict[str, Any] = {"games": {}}
        priced = g.line.notna().to_numpy()
        grid = [w / 20 for w in range(21)]
        weight = min(grid, key=lambda w: log_loss(blend(g.p[priced].to_numpy(), g.market_p[priced].to_numpy(), w), y[priced]))
        self.params["blend"] = dict(game=weight, total=TOTAL_WEIGHT, props=PROPS_WEIGHT, games=int(priced.sum()))
        g["fair"] = blend(g.p.to_numpy(), g.market_p.fillna(0.5).to_numpy(), weight)
        for name, since in (("all", FIRST_TESTED), ("recent", RECENT)):
            m = (g.season >= since).to_numpy() & priced
            out["games"][name] = dict(since=since, model=scores(g.p, m), elo=scores(g.elo_p, m), market=scores(g.market_p, m), fair=scores(g.fair, m),
                                      margin_mae=clean((g.f_margin - g.margin)[m].abs().mean(), 2), market_margin_mae=clean((g.line - g.margin)[m].abs().mean(), 2),
                                      total_mae=clean((g.f_total - g.total48)[m].abs().mean(), 2))
        e = (g.f_margin - g.line).to_numpy()
        beat = np.sign(g.margin - g.line).to_numpy() * np.sign(e)
        out["against_line"] = [dict(gap=t, games=int(m.sum()), hit=clean((beat[m] > 0).mean())) for t in (0, 1, 2, 3, 4)
                               for m in [priced & (np.abs(e) >= t) & (beat != 0)]]
        fav, won = np.maximum(g.p, 1 - g.p).to_numpy(), np.where(g.p >= 0.5, y, 1 - y)
        out["calibration"] = [dict(range=f"{int(lo * 100)}-{int(lo * 100) + 10}%", games=int(m.sum()), predicted=clean(fav[m].mean()), actual=clean(won[m].mean()))
                              for lo in (0.5, 0.6, 0.7, 0.8, 0.9) for m in [(fav >= lo) & (fav < lo + 0.1 + (lo == 0.9))] if m.sum() >= 20]
        out["by_season"] = [dict(season=int(s), **scores(g.p, (g.season == s).to_numpy())) for s in sorted(g.season.unique())]
        out["stats"] = self.stat_report()
        w = self.tested(0)
        out["minutes"] = dict(rmse=clean(np.sqrt(((self.f.pmin - self.mm)[w] ** 2).mean()), 2), last10_rmse=clean(np.sqrt(((self.f.mean10.fillna(12) - self.mm)[w] ** 2).mean()), 2))
        out["archive"] = read_json(DATA / "bookmaker-lines-check.json")
        return out

    def stat_report(self) -> dict[str, Any]:
        """Per statistic: error against the last-10 average, and how often lines were beaten compared with the forecast chance.
        The spread used here is fitted on seasons before RECENT only."""
        out, w = {}, self.tested(12)
        recent = w & (self.season >= RECENT)
        for stat in fc.STATS:
            y, mu = fc.actual(self.a, stat), self.mu[stat]
            v = pd.DataFrame(dict(pid=self.a.pid, y=y))[self.played]
            last10 = v.groupby("pid").y.transform(lambda x: x.shift(1).rolling(10, min_periods=3).mean()).reindex(range(len(y))).to_numpy()
            m = w & np.isfinite(last10)
            rmse = lambda x: clean(np.sqrt(((x - y)[m] ** 2).mean()), 3)  # noqa: E731
            f = self.f[recent]
            a, b = shapes.params(stat, self.shape_of(stat, y, mu, RECENT - 1), f, mu[recent])
            bins: dict[int, list[float]] = {}
            for q in (0.6, 0.8, 1.0, 1.2, 1.5):
                k = np.maximum(np.round(mu[recent] * q), 1)
                p, hit = shapes.at_least(stat, k, mu[recent], a, b), y[recent] >= k
                for i in range(10):
                    z = np.minimum((p * 10).astype(int), 9) == i
                    s = bins.setdefault(i, [0, 0.0, 0.0])
                    s[0] += int(z.sum())
                    s[1] += float(p[z].sum())
                    s[2] += float(hit[z].sum())
            total = sum(s[0] for s in bins.values())
            cal = [dict(range=f"{i * 10}-{i * 10 + 10}%", lines=s[0], predicted=clean(s[1] / s[0]), actual=clean(s[2] / s[0])) for i, s in sorted(bins.items()) if s[0] >= 200]
            out[stat] = dict(games=int(m.sum()), rmse=rmse(mu), last10_rmse=rmse(last10), calibration=cal,
                             calibration_error=clean(sum(abs(s[1] - s[2]) for s in bins.values()) / max(total, 1)))
        return out

    # ------------------------------------------------------------ all together
    def run(self, out: Path) -> dict[str, Any]:
        self.out, t = out, time.time()
        self.minutes(second=False)
        self.strengths()
        self.game_model()
        self.minutes(second=True)
        self.statistics()
        report = self.report()
        stamp = dict(model_version=MODEL_VERSION, trained_at=iso(utcnow()), last_game=str(self.a.date_et.max()), player_games=int(self.played.sum()),
                     games=int(self.games.final.sum()), first_season=int(self.season.min()), possessions=int(self.stints.n.sum()))
        write_json(out / "params.json", {**stamp, **self.params}, indent=1)
        write_json(out / "report.json", {**stamp, **report}, indent=1)
        LOG.info("Training finished in %.0f s", time.time() - t)
        return report


def closing_spreads(path: Path = DATA / "closing-spreads.csv") -> dict[int, float]:
    """Bookmakers' closing line of past games as the expected home margin (from ESPN), only used to judge the model."""
    if not path.exists():
        return {}
    d = pd.read_csv(path)
    return dict(zip(d.gid.astype("int64"), d.home_margin.astype(float)))


def worse(new: dict[str, Any], old: dict[str, Any]) -> list[str]:
    """What got clearly worse against the present models. A month of new games changes the scores by less than these limits."""
    out = []
    a, b = (r["games"]["all"]["model"]["log_loss"] for r in (new, old))
    if a > b + 0.004:
        out.append(f"winners: log loss {a} instead of {b}")
    for stat, r in old["stats"].items():
        if new["stats"][stat]["rmse"] > r["rmse"] * 1.015:
            out.append(f"{stat}: error {new['stats'][stat]['rmse']} instead of {r['rmse']}")
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Train the NBA EDGE models and write the backtest report.")
    p.add_argument("--out", type=Path, default=MODELS)
    p.add_argument("--last", type=int, help="last season to learn from, e.g. 2026 to test the live code on 2026/27")
    p.add_argument("--compare", type=Path, help="folder of the present models: stop with an error when the new ones test worse")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    report = Trainer(args.last).run(args.out)
    LOG.info("Games: %s", report["games"])
    LOG.info("Against the closing line: %s", report["against_line"])
    old = read_json(args.compare / "report.json") if args.compare else None
    if old and (bad := worse(report, old)):
        LOG.error("The new models test worse, the present ones stay: %s", "; ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
