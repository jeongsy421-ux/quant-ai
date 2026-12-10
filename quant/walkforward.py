"""워크포워드 점수 산출 (purge + embargo).

리밸런싱 날짜 D 에서 점수를 낼 때, 학습에 쓰는 샘플 t 는 라벨이 D 종가 시점에 이미 확정된 것만 허용한다.
  라벨 구간 = open[t+1] → open[t+1+h]  ⇒  t ≤ D - (1 + h) - embargo  (거래일 기준)

기존 문제: 학습 창 끝을 `idx_T - 5 - 1` 로 잘랐지만 행 인덱스가 거래일과 일치한다는 가정에 의존했고,
fillna(0) 때문에 미래가 없는 마지막 행들의 라벨이 0으로 학습에 들어갈 수 있었다.
여기서는 거래일 달력 기준으로 자르고 라벨 결측 행은 학습에서 제외한다.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from .config import Config
from .models import make_model, model_features

log = logging.getLogger(__name__)


def training_cutoff(trading_days: pd.DatetimeIndex, d: pd.Timestamp, horizon: int, embargo: int) -> pd.Timestamp | None:
    """D 시점에 라벨이 확정된 가장 늦은 샘플 날짜."""
    pos = trading_days.get_loc(d)
    cut = pos - (1 + horizon) - embargo
    return trading_days[cut] if cut >= 0 else None


def walk_forward_scores(ds: pd.DataFrame, elig_long: pd.Series, rebal: pd.DatetimeIndex,
                        trading_days: pd.DatetimeIndex, cfg: Config) -> pd.DataFrame:
    """반환: date, ticker, score (리밸런싱 날짜 & 투자가능 종목만)."""
    mc, h = cfg.model, cfg.backtest.horizon
    features = model_features(mc)

    data = ds.set_index(["date", "ticker"])
    data = data[elig_long.reindex(data.index, fill_value=False).to_numpy()]
    test = data[data.index.get_level_values("date").isin(rebal)]

    model = make_model(mc, features)
    if not model.needs_training:
        out = test[[]].copy()
        out["score"] = model.predict(test[features]) if len(test) else []
        return out.reset_index()

    # 학습 샘플은 h 일 간격으로만 사용 (겹치는 라벨로 인한 과도한 자기상관 완화)
    train_pool = data.dropna(subset=["fwd_ret_rank"])
    pool_dates = train_pool.index.get_level_values("date")
    stride_days = set(trading_days[::h])
    train_pool = train_pool[pool_dates.isin(stride_days)]
    pool_dates = train_pool.index.get_level_values("date")

    window = pd.Timedelta(days=float(365.25 * mc.train_years))
    results = []
    fitted = None
    for i, d in enumerate(rebal):
        if i % mc.retrain_every == 0 or fitted is None:
            cut = training_cutoff(trading_days, d, h, mc.embargo_days)
            if cut is None:
                continue
            mask = (pool_dates <= cut) & (pool_dates > cut - window)
            tr = train_pool[mask]
            if tr.index.get_level_values("date").nunique() < 20:
                continue  # 학습 기간 부족 — 이 날짜는 점수 없음
            fitted = make_model(mc, features).fit(tr[features], tr["fwd_ret_rank"])
        rows = test[test.index.get_level_values("date") == d]
        if rows.empty:
            continue
        r = rows[[]].copy()
        r["score"] = fitted.predict(rows[features])
        results.append(r)
    if not results:
        return pd.DataFrame(columns=["date", "ticker", "score"])
    return pd.concat(results).reset_index()


def fit_latest(ds: pd.DataFrame, elig_long: pd.Series, asof: pd.Timestamp,
               trading_days: pd.DatetimeIndex, cfg: Config):
    """실전 신호용: asof 시점까지 확정된 라벨로 학습한 모델 (composite 는 그대로)."""
    mc, h = cfg.model, cfg.backtest.horizon
    features = model_features(mc)
    model = make_model(mc, features)
    if not model.needs_training:
        return model
    data = ds.set_index(["date", "ticker"])
    data = data[elig_long.reindex(data.index, fill_value=False).to_numpy()].dropna(subset=["fwd_ret_rank"])
    cut = training_cutoff(trading_days, asof, h, mc.embargo_days)
    dates = data.index.get_level_values("date")
    window = pd.Timedelta(days=float(365.25 * mc.train_years))
    tr = data[(dates <= cut) & (dates > cut - window) & dates.isin(set(trading_days[::h]))]
    if tr.empty:
        raise RuntimeError("학습 데이터가 없습니다")
    return model.fit(tr[features], tr["fwd_ret_rank"])
