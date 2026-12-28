"""Probability distributions of a player's statistics around their expected value.

Points and sums (PRA and so on) follow a shifted gamma distribution (Pearson III) read on whole numbers: average, spread and
skewness are set separately. A negative binomial, the usual choice for counts, is too skewed for points: it put 46% above a
line that was beaten 50% of the time. Rare counts (assists, threes, steals, blocks, turnovers) fit a negative binomial.
Spread and skewness depend on the player and the game: expected value, minutes, how uneven his minutes are, his shot profile.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.optimize import minimize
from scipy.special import gammainc, gammaln
from scipy.stats import nbinom

GAMMA = "gamma"
COUNT = "count"
FAMILY = {"pts": GAMMA, "reb": GAMMA, "ast": COUNT, "fg3m": COUNT, "stl": COUNT, "blk": COUNT, "tov": COUNT, "pra": GAMMA, "pr": GAMMA,
          "pa": GAMMA, "ra": GAMMA, "bs": COUNT}
SPREAD = ["one", "lmu", "lmu2", "lpm", "vol", "gap", "new", "fr3", "ftr"]
SKEW = ["one", "lmu", "vol"]


def design(f: Any, mu: np.ndarray, names: list[str]) -> np.ndarray:
    """What the spread depends on, from the player features and the expected value."""
    g = lambda c: np.asarray(f[c], dtype=float)  # noqa: E731
    pm, lmu = np.maximum(g("pmin"), 4.0), np.log(np.maximum(mu, 0.01))
    shots = np.maximum(g("r120_fga"), 0.01)
    x = {"one": np.ones(len(mu)), "lmu": lmu, "lmu2": lmu ** 2, "lpm": np.log(np.maximum(g("pmin"), 2.0)),
         "vol": np.clip(np.nan_to_num(g("sd10"), nan=6.0) / pm, 0, 1.5), "gap": np.clip(np.abs(g("pmin") - g("um")) / pm, 0, 1),
         "new": np.exp(-g("gw120") / 8), "fr3": np.clip(g("r120_fg3a") / shots, 0, 1), "ftr": np.clip(g("r120_fta") / shots, 0, 1)}
    return np.stack([x[c] for c in names], 1)


# ---------------------------------------------------------------- shifted gamma
def _cdf(x: np.ndarray, mu: np.ndarray, sd: np.ndarray, skew: np.ndarray) -> np.ndarray:
    k = 4 / np.maximum(skew, 0.02) ** 2
    q = k + (x - mu) / sd * np.sqrt(k)
    return np.where(q > 0, gammainc(k, np.maximum(q, 1e-12)), 0.0)


def _gamma_params(b: np.ndarray, xs: np.ndarray, xg: np.ndarray, mu: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n = xs.shape[1]
    sd = np.sqrt(np.maximum(mu, 0.05) * np.exp(np.clip(xs @ b[:n], -1, 3)))
    return sd, np.exp(np.clip(xg @ b[n:], -4, 1.2))


# ---------------------------------------------------------------- one interface for both families
def params(stat: str, coef: list[float] | np.ndarray, f: Any, mu: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(spread, skewness) of the shifted gamma, or (variance / average, zeros) of the negative binomial."""
    b, xs = np.asarray(coef, float), design(f, mu, SPREAD)
    if FAMILY[stat] == GAMMA:
        return _gamma_params(b, xs, design(f, mu, SKEW), mu)
    return 1 + np.exp(np.clip(xs @ b, -9, 3)), np.zeros(len(mu))


def at_least(stat: str, k: np.ndarray | int, mu: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """P(statistic >= k) for whole k."""
    k = np.asarray(k, float)
    if FAMILY[stat] == GAMMA:
        return np.where(k <= 0, 1.0, 1 - _cdf(k - 0.5, mu, a, b))
    phi = np.maximum(a, 1.0005)
    return np.where(k <= 0, 1.0, nbinom.sf(k - 1, np.maximum(mu, 1e-4) / (phi - 1), 1 / phi))


def log_prob(stat: str, y: np.ndarray, mu: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if FAMILY[stat] == GAMMA:
        low = np.where(y <= 0, 0.0, _cdf(y - 0.5, mu, a, b))
        return np.log(np.maximum(_cdf(y + 0.5, mu, a, b) - low, 1e-9))
    phi = np.maximum(a, 1.0005)
    r, p = mu / (phi - 1), 1 / phi
    return gammaln(y + r) - gammaln(r) - gammaln(y + 1) + r * np.log(p) + y * np.log1p(-p)


def fit(stat: str, f: Any, mu: np.ndarray, y: np.ndarray, penalty: float = 1e-4) -> np.ndarray:
    """Coefficients with the highest likelihood on (out-of-sample) forecasts mu and results y."""
    xs, n = design(f, mu, SPREAD), len(SPREAD)
    if FAMILY[stat] == GAMMA:
        xg = design(f, mu, SKEW)

        def loss(b: np.ndarray) -> float:
            sd, g = _gamma_params(b, xs, xg, mu)
            return -log_prob(stat, y, mu, sd, g).mean() + penalty * ((b[1:n] ** 2).sum() + (b[n + 1:] ** 2).sum())
        b0 = np.zeros(n + len(SKEW))
        b0[0], b0[n] = 1.0, -0.6
    else:
        def loss(b: np.ndarray) -> float:
            return -log_prob(stat, y, mu, 1 + np.exp(np.clip(xs @ b, -9, 3)), xs[:, 0]).mean() + penalty * (b[1:] ** 2).sum()
        b0 = np.zeros(n)
        b0[0] = -1.0
    return minimize(loss, b0, method="L-BFGS-B", options=dict(maxiter=200)).x
