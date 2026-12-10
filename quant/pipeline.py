"""백테스트 파이프라인: 패널 → 데이터셋 → 워크포워드 점수 → 포트폴리오 → 평가."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

from .config import Config
from .evaluation import evaluate
from .features import build_dataset, forward_returns
from .models import model_features
from .portfolio import BacktestResult, run_backtest
from .research import research_window, strategy_id, trial_stats
from .universe import eligibility, rebalance_dates
from .walkforward import walk_forward_scores

log = logging.getLogger(__name__)


@dataclass
class Prepared:
    panel: pd.DataFrame
    dataset: pd.DataFrame
    fwd: pd.DataFrame
    elig: pd.DataFrame
    elig_long: pd.Series
    trading_days: pd.DatetimeIndex
    regime_index: pd.Series


def prepare(panel: pd.DataFrame, cfg: Config) -> Prepared:
    features = model_features(cfg.model)
    ds = build_dataset(panel, features, cfg.backtest.horizon, cfg.backtest.delist_return)
    fwd = forward_returns(panel, cfg.backtest.horizon, cfg.backtest.delist_return)
    elig = eligibility(panel, cfg.universe)
    elig_long = elig.stack(future_stack=True)
    elig_long.index.names = ["date", "ticker"]
    trading_days = pd.DatetimeIndex(sorted(panel["date"].unique()))
    # 레짐 판단용: 투자가능 유니버스 동일가중 지수 (종가 기준, T 시점까지 정보만 사용)
    close = panel.pivot(index="date", columns="ticker", values="close").sort_index()
    daily = close.pct_change(fill_method=None).where(elig.shift(1, fill_value=False))
    regime_index = (1 + daily.mean(axis=1).fillna(0)).cumprod()
    return Prepared(panel, ds, fwd, elig, elig_long, trading_days, regime_index)


def feature_coverage(prep: "Prepared", features: list[str], start, end) -> pd.DataFrame:
    """연도 x 피처: **투자가능 종목 전체** 중 피처 값이 있는 비율.

    분모를 데이터셋 행이 아니라 투자가능 종목으로 잡아야 한다. 데이터셋은 피처가 모두 결측인 행을
    이미 버렸기 때문에, 그걸 분모로 쓰면 수급이 통째로 없는 해도 100% 로 보인다.
    """
    el = prep.elig_long[prep.elig_long]
    dates = el.index.get_level_values("date")
    el = el[(dates >= start) & (dates <= end)]
    if el.empty:
        return pd.DataFrame()
    ds = prep.dataset.set_index(["date", "ticker"])[features].reindex(el.index)
    return ds.notna().groupby(ds.index.get_level_values("date").year).mean()


def check_coverage(prep: "Prepared", cfg: Config, start, end) -> None:
    cov = feature_coverage(prep, model_features(cfg.model), start, end)
    if cov.empty:
        return
    bad = cov[cov < cfg.research.min_feature_coverage].stack()
    if len(bad):
        detail = ", ".join(f"{y}년 {f} {v:.0%}" for (y, f), v in bad.items())
        raise ValueError(
            f"피처 데이터가 부족한 구간이 있습니다: {detail}. "
            "결측을 중립값으로 채우면 과거 구간에선 사실상 상수가 되어 검증이 무의미해집니다. "
            "backtest.start 를 데이터가 있는 시점 이후로 옮기거나 해당 기간 데이터를 수집하세요."
        )


def backtest(panel: pd.DataFrame, cfg: Config, final: bool = False,
             benchmark: pd.Series | None = None, prepared: Prepared | None = None) -> tuple[BacktestResult, dict, tuple]:
    prep = prepared or prepare(panel, cfg)
    start, end = research_window(cfg, prep.trading_days[-1], final)
    check_coverage(prep, cfg, start, end)
    rebal = rebalance_dates(prep.trading_days, str(start.date()), str(end.date()), cfg.backtest.horizon)
    if len(rebal) < 10:
        raise ValueError(f"리밸런싱 횟수가 너무 적습니다 ({len(rebal)}회): 기간 {start.date()}~{end.date()}")
    log.info("백테스트 %s ~ %s, 리밸런싱 %d회, 모델=%s", start.date(), end.date(), len(rebal), cfg.model.kind)

    scores = walk_forward_scores(prep.dataset, prep.elig_long, rebal, prep.trading_days, cfg)
    # 홀드아웃 경계: 마지막 기간의 청산이 경계를 넘지 않도록 fwd 를 잘라낸다
    fwd = prep.fwd.copy()
    if not final:
        last_ok = end
        pos = prep.trading_days.searchsorted(last_ok, side="right") - 1 - (1 + cfg.backtest.horizon)
        if pos >= 0:
            fwd.loc[fwd.index > prep.trading_days[pos]] = float("nan")
    result = run_backtest(scores, fwd, prep.elig, cfg, prep.regime_index, benchmark)

    n_trials, sr_var = trial_stats(cfg.research.trials_log, strategy_id(cfg))
    metrics = evaluate(result, cfg, n_trials=n_trials, sr_var_trials=sr_var)
    return result, metrics, (start, end)
