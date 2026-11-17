"""Statistics used in Part 2. NumPy and the standard library only (no SciPy needed)."""
from __future__ import annotations

from statistics import NormalDist

import numpy as np

_N = NormalDist()


def _clip_prop(p: float, n: int) -> float:
    return min(max(p, 1.0 / (n + 1)), n / (n + 1.0))


def median_shift(before, after) -> float:
    return float(np.median(after) - np.median(before))


def bootstrap_shift(before, after, n_resamples=10_000, seed=7):
    rng = np.random.default_rng(seed)
    b, a = np.asarray(before, float), np.asarray(after, float)
    ib = rng.integers(0, b.size, size=(n_resamples, b.size))
    ia = rng.integers(0, a.size, size=(n_resamples, a.size))
    return np.median(a[ia], axis=1) - np.median(b[ib], axis=1)


def percentile_ci(before, after, confidence=0.95, n_resamples=10_000, seed=7):
    thetas = bootstrap_shift(before, after, n_resamples, seed)
    lo, hi = np.percentile(thetas, [100 * (1 - confidence) / 2, 100 * (1 + confidence) / 2])
    return median_shift(before, after), (float(lo), float(hi))


def bca_ci(before, after, confidence=0.95, n_resamples=10_000, seed=7):
    """Bias-corrected and accelerated bootstrap CI for the change in medians (after - before).

    Both groups are resampled independently. Acceleration uses a jackknife that leaves out one
    observation at a time from either group.
    """
    b, a = np.asarray(before, float), np.asarray(after, float)
    if b.size < 2 or a.size < 2:
        raise ValueError("each group needs at least 2 observations")
    theta = median_shift(b, a)
    thetas = bootstrap_shift(b, a, n_resamples, seed)
    prop = (np.sum(thetas < theta) + 0.5 * np.sum(thetas == theta)) / n_resamples
    z0 = _N.inv_cdf(_clip_prop(prop, n_resamples))
    jack = np.array([median_shift(np.delete(b, i), a) for i in range(b.size)] +
                    [median_shift(b, np.delete(a, i)) for i in range(a.size)])
    d = jack.mean() - jack
    denom = 6.0 * (np.sum(d ** 2) ** 1.5)
    acc = float(np.sum(d ** 3) / denom) if denom > 0 else 0.0
    out = []
    for q in ((1 - confidence) / 2, (1 + confidence) / 2):
        zq = _N.inv_cdf(q)
        adj = _N.cdf(z0 + (z0 + zq) / (1 - acc * (z0 + zq)))
        out.append(float(np.percentile(thetas, 100 * _clip_prop(adj, n_resamples))))
    return theta, (out[0], out[1])


def did_median(treat_before, treat_after, ctrl_before, ctrl_after, confidence=0.95, n_resamples=10_000, seed=7):
    """Difference-in-differences of medians with a percentile bootstrap (each cell resampled independently)."""
    cells = [np.asarray(x, float) for x in (treat_before, treat_after, ctrl_before, ctrl_after)]
    if min(c.size for c in cells) < 2:
        raise ValueError("each cell needs at least 2 observations")
    rng = np.random.default_rng(seed)

    def did(tb, ta, cb, ca):
        return (np.median(ta, axis=-1) - np.median(tb, axis=-1)) - (np.median(ca, axis=-1) - np.median(cb, axis=-1))

    point = float(did(*cells))
    res = [c[rng.integers(0, c.size, size=(n_resamples, c.size))] for c in cells]
    boots = did(*res)
    lo, hi = np.percentile(boots, [100 * (1 - confidence) / 2, 100 * (1 + confidence) / 2])
    return point, (float(lo), float(hi))


def interrupted_time_series(weekly_values, adoption_index: int):
    """Segmented regression: y = b0 + b1*t + b2*post + b3*(t - t0)*post.

    Returns level_change (b2) and slope_change (b3) with ordinary least-squares standard errors.
    These SEs ignore autocorrelation, so treat them as approximate.
    """
    y = np.asarray(weekly_values, float)
    t = np.arange(y.size, dtype=float)
    post = (t >= adoption_index).astype(float)
    X = np.column_stack([np.ones_like(t), t, post, (t - adoption_index) * post])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = max(y.size - X.shape[1], 1)
    sigma2 = float(resid @ resid) / dof
    cov = sigma2 * np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.diag(cov))
    return {"level_change": float(beta[2]), "level_change_se": float(se[2]),
            "slope_change": float(beta[3]), "slope_change_se": float(se[3]), "n_weeks": int(y.size)}
