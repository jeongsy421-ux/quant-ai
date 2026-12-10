"""성과 평가와 통계 검정.

기존 문제
- p-value 를 셔플 100회로 계산 (최소 해상도 0.01), L-S 누적수익률 기준.
- 여러 스크립트로 수십 번 조건을 바꿔 돌리고 가장 좋은 결과만 보고 (다중검정 미보정).
여기서는
- IC 순열검정 1000회 (날짜 내 점수 셔플)
- 비용 후 초과수익의 블록 부트스트랩 신뢰구간
- 시도 횟수를 반영한 Deflated Sharpe Ratio (Bailey & López de Prado 2014)
- 사전에 고정한 합격 기준으로 판정
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats


# ── IC ────────────────────────────────────────────────────────────────
def ic_series(scored: pd.DataFrame) -> pd.Series:
    """날짜별 Spearman IC (점수 vs 실현수익률)."""
    def _ic(g: pd.DataFrame) -> float:
        g = g.dropna(subset=["score", "fwd_ret"])
        if len(g) < 5 or g["score"].nunique() < 2:
            return np.nan
        return stats.spearmanr(g["score"], g["fwd_ret"]).statistic
    return scored.groupby("date")[["score", "fwd_ret"]].apply(_ic).dropna()


def ic_summary(ic: pd.Series) -> dict:
    n = len(ic)
    if n < 2:
        return {"n": n, "mean": np.nan, "std": np.nan, "icir": np.nan, "t": np.nan, "hit": np.nan}
    mean, std = ic.mean(), ic.std(ddof=1)
    return {"n": n, "mean": mean, "std": std, "icir": mean / std if std > 0 else np.nan,
            "t": mean / std * math.sqrt(n) if std > 0 else np.nan, "hit": (ic > 0).mean()}


def ic_permutation_pvalue(scored: pd.DataFrame, n_perm: int = 1000, seed: int = 0) -> float:
    """H0: 점수와 수익률이 무관. 날짜 안에서 점수를 섞어 평균 IC 분포를 만든다 (단측)."""
    rng = np.random.default_rng(seed)
    groups = []
    for _, g in scored.dropna(subset=["score", "fwd_ret"]).groupby("date"):
        if len(g) < 5:
            continue
        rs = stats.rankdata(g["score"]); rr = stats.rankdata(g["fwd_ret"])
        rs = (rs - rs.mean()) / (rs.std() + 1e-12); rr = (rr - rr.mean()) / (rr.std() + 1e-12)
        groups.append((rs, rr))
    if not groups:
        return np.nan
    actual = np.mean([np.mean(a * b) for a, b in groups])
    null = np.zeros(n_perm)
    for k in range(n_perm):
        null[k] = np.mean([np.mean(rng.permutation(a) * b) for a, b in groups])
    return float((1 + np.sum(null >= actual)) / (1 + n_perm))


# ── 분위 ──────────────────────────────────────────────────────────────
def quantile_returns(scored: pd.DataFrame, q: int = 5) -> pd.Series:
    """점수 분위별 평균 기간수익률 (Q1=최저 점수, Qq=최고)."""
    s = scored.dropna(subset=["score", "fwd_ret"]).copy()
    s["q"] = s.groupby("date")["score"].transform(
        lambda x: pd.qcut(x.rank(method="first"), q, labels=False) + 1 if len(x) >= q else np.nan)
    return s.dropna(subset=["q"]).groupby(["date", "q"])["fwd_ret"].mean().groupby("q").mean()


# ── 포트폴리오 ────────────────────────────────────────────────────────
def max_drawdown(returns: pd.Series) -> float:
    wealth = (1 + returns.fillna(0)).cumprod()
    return float((wealth / wealth.cummax() - 1).min())


def perf_stats(returns: pd.Series, periods_per_year: float) -> dict:
    r = returns.dropna()
    if len(r) < 2:
        return {}
    years = len(r) / periods_per_year
    total = float((1 + r).prod() - 1)
    vol = r.std(ddof=1) * math.sqrt(periods_per_year)
    return {
        "total": total,
        "cagr": (1 + total) ** (1 / years) - 1 if total > -1 else -1.0,
        "vol": vol,
        "sharpe": r.mean() / r.std(ddof=1) * math.sqrt(periods_per_year) if r.std() > 0 else np.nan,
        "mdd": max_drawdown(r),
        "win_rate": float((r > 0).mean()),
    }


def stationary_bootstrap_ci(x: pd.Series, n_boot: int = 2000, mean_block: float = 4.0,
                            alpha: float = 0.05, seed: int = 0) -> tuple[float, float]:
    """Politis-Romano 정상 부트스트랩으로 평균의 신뢰구간 (자기상관 고려)."""
    v = np.asarray(x.dropna(), dtype=float)
    n = len(v)
    if n < 5:
        return (np.nan, np.nan)
    rng = np.random.default_rng(seed)
    p = 1.0 / mean_block
    means = np.empty(n_boot)
    for b in range(n_boot):
        idx = np.empty(n, dtype=int)
        idx[0] = rng.integers(n)
        jumps = rng.random(n) < p
        starts = rng.integers(n, size=n)
        for i in range(1, n):
            idx[i] = starts[i] if jumps[i] else (idx[i - 1] + 1) % n
        means[b] = v[idx].mean()
    return (float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2)))


def deflated_sharpe(sr: float, n_obs: int, skew: float, kurt: float,
                    n_trials: int, sr_var_trials: float | None) -> float:
    """DSR: 시도 N번 중 최댓값이 우연일 가능성을 반영한 '진짜 SR>0' 확률. sr 은 기간 단위(비연율화)."""
    if n_obs < 3 or not np.isfinite(sr):
        return np.nan
    if n_trials <= 1:
        sr0 = 0.0
    else:
        var = sr_var_trials if (sr_var_trials and sr_var_trials > 0) else 1.0 / n_obs
        g = 0.5772156649
        z1 = stats.norm.ppf(1 - 1.0 / n_trials)
        z2 = stats.norm.ppf(1 - 1.0 / (n_trials * math.e))
        sr0 = math.sqrt(var) * ((1 - g) * z1 + g * z2)
    denom = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr ** 2, 1e-12))
    return float(stats.norm.cdf((sr - sr0) * math.sqrt(n_obs - 1) / denom))


def yearly_table(periods: pd.DataFrame, ic: pd.Series) -> pd.DataFrame:
    p = periods.copy()
    p["year"] = pd.to_datetime(p["date"]).dt.year
    p["excess"] = p["net"] - p["universe_ew"]
    g = p.groupby("year")
    out = pd.DataFrame({
        "periods": g.size(),
        "net": g["net"].apply(lambda r: (1 + r).prod() - 1),
        "universe_ew": g["universe_ew"].apply(lambda r: (1 + r.fillna(0)).prod() - 1),
        "excess_sum": g["excess"].sum(),
        "turnover": g["turnover"].mean(),
    })
    ic_y = ic.groupby(pd.to_datetime(ic.index).year).mean()
    out["ic_mean"] = ic_y.reindex(out.index)
    return out


# ── 판정 ──────────────────────────────────────────────────────────────
CRITERIA = {
    "ic_t": ("IC t-통계량 ≥ 2.0", lambda m: m["ic"]["t"] >= 2.0),
    "perm_p": ("IC 순열검정 p < 0.05", lambda m: m["perm_p"] < 0.05),
    "excess_ci": ("비용 후 초과수익 95% CI 하한 > 0", lambda m: m["excess_ci"][0] > 0),
    "years": ("연도별 초과수익 양수 비율 ≥ 60%", lambda m: m["years_positive"] >= 0.6),
    "dsr": ("Deflated Sharpe ≥ 0.95 (시도 횟수 반영)", lambda m: m["dsr"] >= 0.95),
}


def verdict(metrics: dict) -> tuple[bool, list[tuple[str, bool]]]:
    checks = []
    for _, (label, fn) in CRITERIA.items():
        try:
            ok = bool(fn(metrics))
        except (TypeError, KeyError, ValueError):
            ok = False
        checks.append((label, ok))
    return all(ok for _, ok in checks), checks


def evaluate(result, cfg, n_trials: int = 1, sr_var_trials: float | None = None) -> dict:
    periods = result.periods
    ppy = 252 / cfg.backtest.horizon
    ic = ic_series(result.scored)
    excess = periods["net"] - periods["universe_ew"]
    ex = excess.dropna()
    sr = ex.mean() / ex.std(ddof=1) if len(ex) > 2 and ex.std() > 0 else np.nan
    yt = yearly_table(periods, ic)
    m = {
        "ic": ic_summary(ic),
        "ic_series": ic,
        "perm_p": ic_permutation_pvalue(result.scored, cfg.research.n_permutations, cfg.research.seed),
        "quantiles": quantile_returns(result.scored),
        "strategy": perf_stats(periods["net"], ppy),
        "strategy_gross": perf_stats(periods["gross"], ppy),
        "universe": perf_stats(periods["universe_ew"], ppy),
        "excess_ann": ex.mean() * ppy if len(ex) else np.nan,
        "tracking_error": ex.std(ddof=1) * math.sqrt(ppy) if len(ex) > 2 else np.nan,
        "info_ratio": sr * math.sqrt(ppy) if np.isfinite(sr) else np.nan,
        "excess_sr_period": sr,
        "excess_ci": tuple(v * ppy for v in stationary_bootstrap_ci(ex, cfg.research.n_bootstrap, seed=cfg.research.seed)),
        "turnover": periods["turnover"].mean(),
        "cost_drag_ann": periods["cost"].mean() * ppy,
        "yearly": yt,
        "years_positive": float((yt["excess_sum"] > 0).mean()) if len(yt) else np.nan,
        "n_trials": n_trials,
        "dsr": deflated_sharpe(sr, len(ex), float(stats.skew(ex)) if len(ex) > 2 else 0.0,
                               float(stats.kurtosis(ex, fisher=False)) if len(ex) > 3 else 3.0,
                               n_trials, sr_var_trials),
    }
    if "benchmark" in periods:
        m["benchmark"] = perf_stats(periods["benchmark"], ppy)
    m["passed"], m["checks"] = verdict(m)
    return m
