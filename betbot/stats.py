"""Dependency-free statistics used by the analysis engine.

Everything here is deliberately plain Python: the app ships to a small ARM VM and does not
need numpy/scipy just to fit six coefficients. The implementations are standard textbook
algorithms (IRLS for GLMs, continued fractions for incomplete beta/gamma, Acklam for the
normal quantile, percentile bootstrap). They are fast enough for a few thousand matches.
"""
from __future__ import annotations

import math
import random

# ---------------------------------------------------------------- basics ---


def mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def variance(xs, ddof: int = 1) -> float:
    xs = list(xs)
    n = len(xs)
    if n - ddof <= 0:
        return 0.0
    m = mean(xs)
    return sum((x - m) ** 2 for x in xs) / (n - ddof)


def stdev(xs, ddof: int = 1) -> float:
    return math.sqrt(variance(xs, ddof))


def quantile(xs, q: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    if len(xs) == 1:
        return float(xs[0])
    pos = (len(xs) - 1) * min(max(q, 0.0), 1.0)
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def safe_div(a: float, b: float, default: float = 0.0) -> float:
    return a / b if b else default


def wilson(k: int, n: int, z: float = 1.96) -> dict:
    """Wilson score interval for a binomial proportion (better than normal at small n)."""
    if n <= 0:
        return {"p": 0.0, "lo": 0.0, "hi": 1.0}
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return {"p": p, "lo": max(0.0, centre - half), "hi": min(1.0, centre + half)}


# ------------------------------------------------------- distributions ----


def norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def norm_ppf(p: float) -> float:
    """Acklam's inverse normal CDF, |error| < 1.15e-9."""
    if p <= 0:
        return -8.0
    if p >= 1:
        return 8.0
    a = (-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00)
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Lentz's method)."""
    maxit, eps, fpmin = 300, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > fpmin else fpmin)
    h = d
    for m in range(1, maxit + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > fpmin else fpmin)
        c = 1.0 + aa / c
        c = c if abs(c) > fpmin else fpmin
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > fpmin else fpmin)
        c = 1.0 + aa / c
        c = c if abs(c) > fpmin else fpmin
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a,b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    logbt = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
             + a * math.log(x) + b * math.log1p(-x))
    bt = math.exp(logbt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def betainc_inv(p: float, a: float, b: float) -> float:
    """Inverse regularised incomplete beta by bisection (monotone, so this is safe)."""
    p = clamp(p, 1e-12, 1 - 1e-12)
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if betainc(a, b, mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def beta_posterior(k: int, n: int, a: float = 1.0, b: float = 1.0) -> dict:
    """Beta-binomial posterior: uniform prior unless the caller supplies history."""
    A, B = a + max(k, 0), b + max(n - k, 0)
    return {"mean": A / (A + B), "lo": betainc_inv(0.025, A, B),
            "hi": betainc_inv(0.975, A, B), "a": A, "b": B, "n": n}


def _gammainc_upper(a: float, x: float) -> float:
    if x <= 0:
        return 1.0
    if x < a + 1.0:
        ap, s, d = a, 1.0 / a, 1.0 / a
        for _ in range(500):
            ap += 1
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-14:
                break
        return 1.0 - s * math.exp(-x + a * math.log(x) - math.lgamma(a))
    fpmin, b, c, d, h = 1e-300, x + 1.0 - a, 1.0 / fpmin, 1.0 / (x + 1.0 - a), 1.0 / (x + 1.0 - a)
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = d if abs(d) > fpmin else fpmin
        c = b + an / c
        c = c if abs(c) > fpmin else fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return h * math.exp(-x + a * math.log(x) - math.lgamma(a))


def chi2_sf(x: float, df: float) -> float:
    return _gammainc_upper(df / 2.0, x / 2.0)


def t_sf(t: float, df: float) -> float:
    """Upper tail of Student's t."""
    if df <= 0:
        return 0.5
    return 0.5 * betainc(df / 2.0, 0.5, df / (df + t * t))


def t_pvalue(t: float, df: float) -> float:
    return min(1.0, 2.0 * t_sf(abs(t), df))


# --------------------------------------------------------- linear algebra ---


def mat_inv(a):
    n = len(a)
    m = [list(row) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("singular matrix")
        m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        m[col] = [v / pv for v in m[col]]
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if f:
                m[r] = [v - f * w for v, w in zip(m[r], m[col])]
    return [row[n:] for row in m]


def cholesky(a):
    n = len(a)
    low = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = a[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
            if i == j:
                low[i][j] = math.sqrt(max(s, 1e-12))
            else:
                low[i][j] = s / low[j][j]
    return low


def mvnormal_samples(beta, cov, count: int, seed: int = 7):
    """Sample coefficient vectors from N(beta, cov) via the Cholesky factor."""
    low = cholesky(cov)
    rng = random.Random(seed)
    k = len(beta)
    out = []
    for _ in range(count):
        z = [rng.gauss(0.0, 1.0) for _ in range(k)]
        out.append([beta[i] + sum(low[i][j] * z[j] for j in range(i + 1)) for i in range(k)])
    return out


# ------------------------------------------------------------- regression ---


def _design(xs):
    return [[1.0] + [float(v) for v in row] for row in xs]


def ols(x, y, names=None) -> dict:
    """Ordinary least squares with an intercept. x is a list of feature rows."""
    y = [float(v) for v in y]
    X = _design(x)
    n, k = len(X), len(X[0])
    if n <= k:
        raise ValueError("not enough observations")
    xtx = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)]
    xty = [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)]
    beta = [row[-1] for row in _augmented_solve(xtx, xty)]
    fitted = [dot(beta, X[i]) for i in range(n)]
    resid = [y[i] - fitted[i] for i in range(n)]
    rss = sum(e * e for e in resid)
    ybar = mean(y)
    tss = sum((v - ybar) ** 2 for v in y)
    dof = n - k
    sigma2 = rss / dof if dof > 0 else 0.0
    cov = mat_inv(xtx)
    se = [math.sqrt(max(sigma2 * cov[i][i], 0.0)) for i in range(k)]
    stats = [(beta[i] / se[i] if se[i] else 0.0) for i in range(k)]
    pvals = [t_pvalue(stats[i], dof) for i in range(k)]
    names = ["const"] + list(names or [f"x{i}" for i in range(1, k)])
    return {"n": n, "k": k, "beta": beta, "se": se, "t": stats, "p": pvals,
            "names": names, "r2": 1 - rss / tss if tss else 0.0,
            "adj_r2": 1 - (1 - (1 - rss / tss if tss else 0.0)) * (n - 1) / dof if dof else 0.0,
            "rmse": math.sqrt(rss / n) if n else 0.0, "sigma": math.sqrt(max(sigma2, 0.0)),
            "cov": cov, "fitted": fitted, "residuals": resid}


def _augmented_solve(a, b):
    """Gaussian elimination returning [row + rhs]; used where we need the last column."""
    n = len(a)
    m = [list(a[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("singular matrix")
        m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] / pv
            if f:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return [[v] for v in x]


def logistic(x, y, l2: float = 1e-6, iters: int = 80, names=None) -> dict:
    """Binary logistic regression via IRLS with a tiny ridge term for stability."""
    y = [1.0 if v else 0.0 for v in y]
    X = _design(x)
    n, k = len(X), len(X[0])
    if n <= k:
        raise ValueError("not enough observations")
    beta = [0.0] * k
    xtwx = None
    for _ in range(iters):
        eta = [dot(beta, row) for row in X]
        mu = [1.0 / (1.0 + math.exp(-clamp(e, -30, 30))) for e in eta]
        w = [max(m * (1 - m), 1e-9) for m in mu]
        z = [eta[i] + (y[i] - mu[i]) / w[i] for i in range(n)]
        xtwx = [[sum(w[i] * X[i][a] * X[i][b] for i in range(n)) + (l2 if a == b and a else 0)
                 for b in range(k)] for a in range(k)]
        xtwz = [sum(w[i] * X[i][a] * z[i] for i in range(n)) for a in range(k)]
        new = [row[-1] for row in _augmented_solve(xtwx, xtwz)]
        if max(abs(new[i] - beta[i]) for i in range(k)) < 1e-8:
            beta = new
            break
        beta = new
    eta = [dot(beta, row) for row in X]
    p = [1.0 / (1.0 + math.exp(-clamp(e, -30, 30))) for e in eta]
    ll = sum(y[i] * math.log(max(p[i], 1e-12)) + (1 - y[i]) * math.log(max(1 - p[i], 1e-12))
             for i in range(n))
    base = sum(y) / n
    ll0 = n * (base * math.log(max(base, 1e-12)) + (1 - base) * math.log(max(1 - base, 1e-12)))
    cov = mat_inv(xtwx)
    se = [math.sqrt(max(cov[i][i], 0.0)) for i in range(k)]
    zval = [beta[i] / se[i] if se[i] else 0.0 for i in range(k)]
    names = ["const"] + list(names or [f"x{i}" for i in range(1, k)])
    return {"n": n, "beta": beta, "se": se, "z": zval,
            "p": [2 * (1 - norm_cdf(abs(v))) for v in zval], "names": names,
            "logloss": -ll / n, "accuracy": sum((p[i] >= 0.5) == (y[i] == 1)
                                                for i in range(n)) / n,
            "auc": auc(p, y), "pseudo_r2": 1 - ll / ll0 if ll0 else 0.0,
            "cov": cov, "fitted": p}


def poisson(x, y, l2: float = 1e-6, iters: int = 80, names=None) -> dict:
    """Poisson GLM with a log link: the natural model for football goals."""
    y = [float(v) for v in y]
    X = _design(x)
    n, k = len(X), len(X[0])
    if n <= k:
        raise ValueError("not enough observations")
    beta = [math.log(max(mean(y), 1e-3))] + [0.0] * (k - 1)
    xtwx = None
    for _ in range(iters):
        eta = [dot(beta, row) for row in X]
        mu = [math.exp(clamp(e, -8, 4)) for e in eta]
        w = [max(m, 1e-6) for m in mu]
        z = [eta[i] + (y[i] - mu[i]) / w[i] for i in range(n)]
        xtwx = [[sum(w[i] * X[i][a] * X[i][b] for i in range(n)) + (l2 if a == b and a else 0)
                 for b in range(k)] for a in range(k)]
        xtwz = [sum(w[i] * X[i][a] * z[i] for i in range(n)) for a in range(k)]
        new = [row[-1] for row in _augmented_solve(xtwx, xtwz)]
        if max(abs(new[i] - beta[i]) for i in range(k)) < 1e-9:
            beta = new
            break
        beta = new
    eta = [dot(beta, row) for row in X]
    mu = [math.exp(clamp(e, -8, 4)) for e in eta]
    ll = sum(y[i] * eta[i] - mu[i] - math.lgamma(y[i] + 1) for i in range(n))
    dev = 2 * sum((y[i] * math.log(y[i] / mu[i]) if y[i] > 0 else 0.0) - (y[i] - mu[i])
                  for i in range(n))
    ybar = mean(y)
    ll0 = sum(y[i] * math.log(max(ybar, 1e-9)) - ybar - math.lgamma(y[i] + 1) for i in range(n))
    cov = mat_inv(xtwx)
    se = [math.sqrt(max(cov[i][i], 0.0)) for i in range(k)]
    zval = [beta[i] / se[i] if se[i] else 0.0 for i in range(k)]
    names = ["const"] + list(names or [f"x{i}" for i in range(1, k)])
    return {"n": n, "beta": beta, "se": se, "z": zval,
            "p": [2 * (1 - norm_cdf(abs(v))) for v in zval], "names": names,
            "deviance": dev, "aic": -2 * ll + 2 * k, "pseudo_r2": 1 - ll / ll0 if ll0 else 0.0,
            "cov": cov, "fitted": mu}


# ---------------------------------------------------------------- metrics ---


def brier(ps, ys) -> float:
    return mean([(p - y) ** 2 for p, y in zip(ps, ys)])


def log_loss(ps, ys, eps: float = 1e-9) -> float:
    return -mean([y * math.log(max(p, eps)) + (1 - y) * math.log(max(1 - p, eps))
                  for p, y in zip(ps, ys)])


def auc(ps, ys) -> float:
    """Rank-based AUC with tie handling."""
    pairs = sorted(zip(ps, ys))
    n1 = sum(1 for _, y in pairs if y == 1)
    n0 = len(pairs) - n1
    if not n1 or not n0:
        return 0.5
    rank_sum, i = 0.0, 0
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        avg_rank = (i + j) / 2 + 1
        rank_sum += avg_rank * sum(1 for _, y in pairs[i:j + 1] if y == 1)
        i = j + 1
    return (rank_sum - n1 * (n1 + 1) / 2) / (n1 * n0)


def calibration(ps, ys, bins: int = 10) -> list:
    edges = [i / bins for i in range(bins + 1)]
    out = []
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        idx = [j for j, p in enumerate(ps) if (lo <= p < hi) or (i == bins - 1 and p == hi)]
        if not idx:
            continue
        out.append({"lo": round(lo, 3), "hi": round(hi, 3), "n": len(idx),
                    "predicted": round(mean(ps[j] for j in idx), 4),
                    "observed": round(mean(ys[j] for j in idx), 4)})
    return out


def ece(ps, ys, bins: int = 10) -> float:
    """Expected calibration error: sample-weighted mean |predicted - observed| over bins."""
    ps, ys = list(ps), list(ys)
    n = len(ps)
    if not n:
        return 0.0
    total = 0.0
    for c in calibration(ps, ys, bins=bins):
        total += (c["n"] / n) * abs(c["predicted"] - c["observed"])
    return total


def bh_adjust(pvals) -> list:
    """Benjamini-Hochberg false-discovery-rate adjusted p-values (q-values).

    With many pattern tests, the smallest p-value is expected to look impressive by chance.
    Controlling the false discovery rate keeps "signal" verdicts from being pure multiple-testing
    artefacts.
    """
    pvals = [clamp(float(p), 0.0, 1.0) for p in pvals]
    n = len(pvals)
    if not n:
        return []
    order = sorted(range(n), key=lambda i: pvals[i])
    q = [0.0] * n
    running = 1.0
    for rank in range(n, 0, -1):
        i = order[rank - 1]
        running = min(running, pvals[i] * n / rank)
        q[i] = clamp(running, 0.0, 1.0)
    return q


def skill(model_score: float, reference_score: float, higher_is_better: bool = False) -> float:
    """Brier skill score. Positive means the model beats the reference."""
    if reference_score == 0:
        return 0.0
    return (1 - model_score / reference_score) if not higher_is_better else \
        (model_score / reference_score - 1)


def max_drawdown(equity) -> float:
    peak, worst = -1e18, 0.0
    for v in equity:
        peak = max(peak, v)
        worst = min(worst, v - peak)
    return worst


def bootstrap_mean(xs, n: int = 2000, alpha: float = 0.05, seed: int = 7) -> dict:
    xs = list(xs)
    if not xs:
        return {"mean": 0.0, "lo": 0.0, "hi": 0.0, "n": 0}
    rng = random.Random(seed)
    m = len(xs)
    means = []
    for _ in range(n):
        means.append(sum(xs[rng.randrange(m)] for _ in range(m)) / m)
    return {"mean": mean(xs), "lo": quantile(means, alpha / 2),
            "hi": quantile(means, 1 - alpha / 2), "n": m}


def bootstrap_stat(fn, data, n: int = 1500, alpha: float = 0.05, seed: int = 7) -> dict:
    data = list(data)
    if not data:
        return {"value": 0.0, "lo": 0.0, "hi": 0.0, "n": 0}
    rng = random.Random(seed)
    m = len(data)
    vals = []
    for _ in range(n):
        vals.append(fn([data[rng.randrange(m)] for _ in range(m)]))
    return {"value": fn(data), "lo": quantile(vals, alpha / 2),
            "hi": quantile(vals, 1 - alpha / 2), "n": m}


# ------------------------------------------------------------- time series ---


def ema(xs, span: int) -> list:
    alpha = 2.0 / (span + 1.0)
    out, prev = [], None
    for x in xs:
        prev = x if prev is None else alpha * x + (1 - alpha) * prev
        out.append(prev)
    return out


def rsi(xs, period: int = 14) -> float:
    """Wilder RSI. For odds a low RSI means the price has been falling (money arriving)."""
    if len(xs) < period + 1:
        return 50.0
    gains = losses = 0.0
    for i in range(1, period + 1):
        ch = xs[i] - xs[i - 1]
        gains += max(ch, 0.0)
        losses += max(-ch, 0.0)
    ag, al = gains / period, losses / period
    for i in range(period + 1, len(xs)):
        ch = xs[i] - xs[i - 1]
        ag = (ag * (period - 1) + max(ch, 0.0)) / period
        al = (al * (period - 1) + max(-ch, 0.0)) / period
    if al == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def series_trend(xs) -> dict:
    """OLS of value on index: slope per step, t-stat, R²."""
    n = len(xs)
    if n < 3:
        return {"slope": 0.0, "t": 0.0, "r2": 0.0, "n": n}
    xbar, ybar = (n - 1) / 2.0, mean(xs)
    sxx = sum((i - xbar) ** 2 for i in range(n))
    sxy = sum((i - xbar) * (v - ybar) for i, v in enumerate(xs))
    slope = sxy / sxx
    resid = [xs[i] - (ybar + slope * (i - xbar)) for i in range(n)]
    rss = sum(e * e for e in resid)
    tss = sum((v - ybar) ** 2 for v in xs)
    r2 = 1 - rss / tss if tss else 0.0
    df = n - 2
    se = math.sqrt(rss / df / sxx) if df > 0 else 0.0
    return {"slope": slope, "t": slope / se if se else 0.0, "r2": r2, "n": n}


def stdev_returns(xs) -> float:
    if len(xs) < 2:
        return 0.0
    rets = [(xs[i] / xs[i - 1] - 1.0) for i in range(1, len(xs)) if xs[i - 1]]
    return stdev(rets) if len(rets) > 1 else 0.0
