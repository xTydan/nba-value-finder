"""From the player book to forecasts: minutes, margin, total, player statistics. Shared by the training and the live run."""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import log_ndtr, ndtr

from . import shapes
from .common import MODELS

# ---------------------------------------------------------------- what the models look at
MINUTES1 = ["um", "ume", "base", "ap5", "ap10", "m1", "mean5", "mean10", "sd10", "max10", "s1", "s3", "s10", "mg8", "gw8", "mg30", "gw30",
            "mg120", "gw120", "mg500", "gw500", "st30", "ago", "miss", "rest", "g7", "rank", "rankp", "teamn", "sg", "cg", "same", "pos", "dem",
            "dem_d30", "dem_d120", "demp", "demp_d30", "demp_d120", "usg", "r120_pts", "r120_dreb", "r120_ast", "r120_blk", "playoff", "n1",
            "n2", "n3", "nm3", "nm5", "nm10", "min5", "mt30", "b2b", "r120_fga", "r120_oreb", "r120_stl", "r120_fg3a", "r120_pf", "r30_pts"]
MINUTES2 = MINUTES1 + ["spr", "aspr", "total"]
OPP_LINEUP = ["oreb", "dreb", "blk", "stl", "tov", "pf", "ast"]
COMMON = ["pmin", "pplay", "um", "nm5", "n1", "sd10", "s1", "st30", "rank", "rankp", "pos", "home", "rest", "b2b", "pace", "spr", "aspr",
          "total", "tpts", "opts", "playoff", "sg", "cg", "ago", "miss", "same", "ap5", "dem_d30", "demp_d30", "dem_d120", "demp_d120", "tusg",
          "tusg_d30", "tusg_d120", "treb", "treb_d30", "treb_d120", "tast", "tast_d30", "tast_d120", "usg", "gw8", "gw30", "gw120"]
OWN = {"pts": ["pts", "fga", "fta", "fg3a", "fg3m", "tov", "ast"], "reb": ["oreb", "dreb", "blk", "fg3a", "pf"], "ast": ["ast", "tov", "fga", "pts"],
       "fg3m": ["fg3m", "fg3a", "fga", "pts"], "stl": ["stl", "pf", "tov"], "blk": ["blk", "pf", "oreb", "dreb"], "tov": ["tov", "ast", "fga", "fta"]}
ALLOWED = {"pts": ["pts", "fga", "fta", "fg3m", "fgm"], "reb": ["oreb", "dreb", "fga", "fgm"], "ast": ["ast", "fg3m", "fgm", "tov"],
           "fg3m": ["fg3m", "fg3a", "fga"], "stl": ["stl", "tov"], "blk": ["blk", "oreb", "fga"], "tov": ["tov", "stl"]}
FACING = {"pts": ["blk", "stl", "pf", "dreb"], "reb": ["oreb", "dreb", "blk"], "ast": ["stl", "blk"], "fg3m": ["blk", "stl"], "stl": ["tov", "ast"],
          "blk": ["oreb", "blk"], "tov": ["stl", "pf"]}
PARTS = {"pra": ["pts", "reb", "ast"], "pr": ["pts", "reb"], "pa": ["pts", "ast"], "ra": ["reb", "ast"], "bs": ["blk", "stl"]}
STATS = list(OWN) + list(PARTS)
COUNTS = ["pts", "oreb", "dreb", "ast", "stl", "blk", "tov", "fg3m", "fga"]
MARGIN = ["xp", "tm", "neutral", "b2b_h", "b2b_a", "alt", "po"]
TOTAL = ["base", "pt", "tdev", "b2b_h", "b2b_a", "po", "alt", "ax"]
PACE = ["tpace", "b2b_h", "b2b_a", "po"]
TEAM_MINUTES = 241.5
NORMALIZE = 0.75                 # how far a team's forecast minutes are moved to TEAM_MINUTES
PMIN_FLOOR = 0.5


def stat_features(stat: str) -> list[str]:
    parts = PARTS.get(stat, [stat])
    f = list(COMMON)
    for p in parts:
        for c in OWN[p]:
            f += [f"r{h}_{c}" for h in ((8, 30, 120, 500) if len(parts) == 1 else (30, 120, 500))]
        for c in ALLOWED[p]:
            f += ["fa_" + c, "fp_" + c]
        f += ["ol_" + c for c in FACING[p]]
    return list(dict.fromkeys(f))


# ---------------------------------------------------------------- minutes
def even_out(pmin: np.ndarray, pplay: np.ndarray, unit: np.ndarray, share: float = NORMALIZE) -> np.ndarray:
    """A team has 240 minutes to give (a little more with overtime): move the forecasts of its players towards that sum."""
    code = pd.factorize(unit)[0]
    m = np.clip(pmin, PMIN_FLOOR, 46.0)
    z = np.log(m / (48 - m))
    s = 1 / (1 + np.exp(-z))
    total = np.bincount(code, m * pplay)[code]
    slope = np.bincount(code, 48 * s * (1 - s) * pplay)[code]
    return 48 / (1 + np.exp(-(z + share * (TEAM_MINUTES - total) / np.maximum(slope, 1e-6))))


# ---------------------------------------------------------------- teams
def unit_strength(off: np.ndarray, dfn: np.ndarray, weight: np.ndarray, unit: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Offence and defence of each unit (0..max): players' ratings weighted by expected minutes, five on court."""
    w = np.bincount(unit, weight)
    w = np.maximum(w, 1e-9)
    return 5 * np.bincount(unit, off * weight) / w, 5 * np.bincount(unit, dfn * weight) / w


def game_inputs(o_h: Any, d_h: Any, o_a: Any, d_a: Any, team: dict[str, Any], b2b_h: Any, b2b_a: Any, neutral: Any, altitude: Any, playoff: Any) -> dict[str, np.ndarray]:
    """Inputs of the margin, total and pace equations. team: forecasts of the team fit (t_h, t_a, t_pace, t_base)."""
    o_h, d_h, o_a, d_a = (np.asarray(x, float) for x in (o_h, d_h, o_a, d_a))
    th, ta, tp, tb = (np.asarray(team[k], float) for k in ("t_h", "t_a", "t_pace", "t_base"))
    xp = ((o_h + d_a) - (o_a + d_h)) * tp
    one = np.ones_like(xp)
    x = dict(xp=xp, tm=(th - ta) * tp / 100, neutral=np.asarray(neutral, float) * one, b2b_h=np.asarray(b2b_h, float) * one,
             b2b_a=np.asarray(b2b_a, float) * one, alt=np.asarray(altitude, float) * one, po=np.asarray(playoff, float) * one,
             base=2 * tb * tp / 100, pt=(o_h + d_a + o_a + d_h) * 100, tdev=th + ta - 2 * tb, ax=np.abs(xp), tpace=tp * one)
    return x


def linear(x: dict[str, np.ndarray], names: list[str], coef: list[float]) -> np.ndarray:
    return coef[0] + sum(c * x[n] for n, c in zip(names, coef[1:]))


KNOTS = [0.5, 3.5, 7.5, 12.5, 18.5, 30.5]


def _knot_weights(lines: np.ndarray) -> np.ndarray:
    """Each line as a mix of the two knots around it."""
    k, x = np.array(KNOTS), np.minimum(np.asarray(lines, float), KNOTS[-1])
    j = np.clip(np.searchsorted(k, x, side="right") - 1, 0, len(k) - 2)
    t = (x - k[j]) / (k[j + 1] - k[j])
    w = np.zeros((len(x), len(k)))
    w[np.arange(len(x)), j], w[np.arange(len(x)), j + 1] = 1 - t, t
    return w


def fit_margin(forecast: np.ndarray, margin: np.ndarray) -> dict[str, list[float]]:
    """How the final margin spreads around its forecast: P(margin > line) = ndtr(slope x forecast - shift), slope and shift
    given at KNOTS. A plain normal distribution is wrong where it matters most, near zero: a game cannot end level and
    close games are fouled and played out, so it put both teams' chance to win by 2 or more 2 points too low. Tested on
    later seasons: log loss of lines within 6 points of zero 0.5785 instead of 0.5801, of winners 0.5878 instead of 0.5888."""
    lines, n = np.arange(0.5, 31.0), len(KNOTS)
    w, m, y = _knot_weights(lines), np.r_[forecast, -forecast], np.r_[margin, -margin]      # both teams' side of every game

    def loss(p: np.ndarray) -> tuple[float, np.ndarray]:
        shift, slope = w[:, 1:] @ p[:n - 1], w @ p[n - 1:]
        total, gs, gb = 0.0, np.zeros(len(lines)), np.zeros(len(lines))
        for i, line in enumerate(lines):
            z, up = slope[i] * m - shift[i], y > line
            lp = np.where(up, log_ndtr(z), log_ndtr(-z))
            r = np.where(up, 1, -1) * np.exp(-z * z / 2 - lp) / np.sqrt(2 * np.pi)
            total, gs[i], gb[i] = total - lp.sum(), r.sum(), -(r * m).sum()
        k = len(m) * len(lines)
        return total / k, np.r_[w[:, 1:].T @ gs, w.T @ gb] / k
    start = np.r_[(np.array(KNOTS[1:]) - 0.5) / 13.5, np.full(n, 1 / 13.5)]
    p = minimize(loss, start, jac=True, method="L-BFGS-B", options=dict(maxiter=300, ftol=1e-13, gtol=1e-9)).x
    return dict(shift=[0.0] + [round(float(x), 5) for x in p[:n - 1]], slope=[round(float(x), 6) for x in p[n - 1:]])


class GameShape:
    """Chances of the final score: the margin as in `fit_margin`; the total is close to normal, overtime adds to it."""

    def __init__(self, p: dict[str, Any]):
        self.shift, self.slope = np.array(p["margin_shape"]["shift"]), np.array(p["margin_shape"]["slope"])
        self.sd_total, self.sd_team = p["sd_total"], p["sd_team"]
        self.ot_a, self.ot_b, self.ot_points, self.ot_sd = p["ot_a"], p["ot_b"], p["ot_points"], p["ot_sd"]

    def home_wins(self, margin: np.ndarray) -> np.ndarray:
        return self.home_covers(margin, 0.5)

    def home_covers(self, margin: np.ndarray, line: float) -> np.ndarray:
        """P(home margin > line) for a half-point line: line 4.5 = home wins by 5 or more, -4.5 = home loses by 4 or less."""
        w = _knot_weights(np.array([abs(line)]))[0]
        shift = w @ self.shift + max(0.0, abs(line) - KNOTS[-1]) * (self.shift[-1] - self.shift[-2]) / (KNOTS[-1] - KNOTS[-2])
        return ndtr((w @ self.slope) * np.asarray(margin, float) - np.sign(line) * shift)

    def overtime(self, margin: np.ndarray) -> np.ndarray:
        return self.ot_a * np.exp(-self.ot_b * np.abs(np.asarray(margin, float)))

    def over(self, total48: np.ndarray, margin: np.ndarray, line: float) -> np.ndarray:
        """P(points of both teams > line), overtime included as on Polymarket."""
        t, q = np.asarray(total48, float), self.overtime(margin)
        return (1 - q) * ndtr((t - line) / self.sd_total) + q * ndtr((t + self.ot_points - line) / np.hypot(self.sd_total, self.ot_sd))

    def team_over(self, points48: np.ndarray, margin: np.ndarray, line: float) -> np.ndarray:
        """P(points of one team > line)."""
        t, q = np.asarray(points48, float), self.overtime(margin)
        return (1 - q) * ndtr((t - line) / self.sd_team) + q * ndtr((t + self.ot_points / 2 - line) / np.hypot(self.sd_team, self.ot_sd / 2))

    def expected_total(self, total48: np.ndarray, margin: np.ndarray) -> np.ndarray:
        return np.asarray(total48, float) + self.overtime(margin) * self.ot_points


def add_game(f: pd.DataFrame, margin: np.ndarray, total48: np.ndarray, pace: np.ndarray) -> None:
    """Game forecast from the player's side: his team's expected margin, points of both teams, pace."""
    f["spr"], f["total"], f["pace"] = margin, total48, pace
    f["aspr"] = np.abs(margin)
    f["tpts"], f["opts"] = (total48 + margin) / 2, (total48 - margin) / 2


# ---------------------------------------------------------------- player statistics
def structural(f: pd.DataFrame) -> dict[str, np.ndarray]:
    """First estimate: possessions x his corrected rate x what the opponent allows (all players and his position)."""
    po = f.pmin.to_numpy(float) * f.pace.to_numpy(float) / 48
    out = {}
    for c in COUNTS:
        rate = 0.35 * f["r30_" + c].to_numpy(float) + 0.40 * f["r120_" + c].to_numpy(float) + 0.25 * f["r500_" + c].to_numpy(float)
        out[c] = po * rate * 0.5 * (f["fa_" + c].to_numpy(float) + f["fp_" + c].to_numpy(float))
    out["reb"] = out["oreb"] + out["dreb"]
    for c, parts in PARTS.items():
        out[c] = sum(out[p] for p in parts)
    return {c: np.maximum(v, 0.01) for c, v in out.items()}


def actual(players: pd.DataFrame, stat: str) -> np.ndarray:
    a = {"reb": players.oreb + players.dreb}
    get = lambda c: a[c] if c in a else players[c]  # noqa: E731
    return sum(get(c).to_numpy(float) for c in PARTS.get(stat, [stat]))


# ---------------------------------------------------------------- saved models
class Models:
    def __init__(self, folder: Path = MODELS):
        self.folder = Path(folder)
        self.params: dict[str, Any] = json.loads((self.folder / "params.json").read_text(encoding="utf-8"))
        self.boost: dict[str, lgb.Booster] = {}
        self.shape = GameShape(self.params["game"])

    def booster(self, name: str) -> lgb.Booster:
        if name not in self.boost:
            with gzip.open(self.folder / f"{name}.txt.gz", "rt", encoding="utf-8") as fh:
                self.boost[name] = lgb.Booster(model_str=fh.read())
        return self.boost[name]

    def minutes(self, f: pd.DataFrame, unit: np.ndarray, second: bool) -> tuple[np.ndarray, np.ndarray]:
        names, s = (MINUTES2, "2") if second else (MINUTES1, "1")
        pmin = np.asarray(self.booster("minutes" + s).predict(f[names]))
        pplay = np.asarray(self.booster("play" + s).predict(f[names]))
        return (even_out(pmin, pplay, unit) if second else pmin), pplay

    def margin(self, x: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        g = self.params["game"]
        return linear(x, MARGIN, g["margin"]), linear(x, TOTAL, g["total"]), linear(x, PACE, g["pace"])

    def statistic(self, stat: str, f: pd.DataFrame, first: dict[str, np.ndarray]) -> np.ndarray:
        raw = np.asarray(self.booster("stat_" + stat).predict(f[stat_features(stat)], raw_score=True))
        return np.exp(raw) * first[stat] * self.params["stats"][stat]["scale"]

    def spread(self, stat: str, f: pd.DataFrame, mu: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return shapes.params(stat, self.params["stats"][stat]["shape"], f, mu)


def save_booster(b: lgb.Booster, name: str, folder: Path = MODELS) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    # mtime=0: the same model always gives the same file, so git sees a change only when the model changed
    with open(folder / f"{name}.txt.gz", "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
        fh.write(b.model_to_string().encode("utf-8"))
