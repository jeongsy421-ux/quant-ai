"""피처·라벨 계산 (point-in-time).

규칙
1. 날짜 T의 피처는 T 종가까지의 정보만 쓴다. (테스트: 미래 가격을 바꿔도 T 피처 불변)
2. 라벨은 실제 체결 가능한 수익률: T+1 시가 매수 → T+1+h 시가 매도.
   (기존: T 종가 신호로 T 종가 체결 = 이미 끝난 가격으로 거래하는 look-ahead)
3. 워밍업 결측은 NaN 그대로 둔다. (기존: fillna(0) → MA5=0, 미래수익률=0 이 학습에 섞임)
4. 종목 피처만 날짜별 횡단면 순위로 정규화한다.
   (기존: S&P500·환율·VIX 같은 시장 공통 피처까지 날짜별 z-score → 같은 날 모든 종목 값이
    같으므로 전부 0이 됨. 25개 피처 중 6개가 상수였고, news_sentiment 는 원래 상수 0)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .data.schema import to_wide

# 이름 → (설명, 경제적 가설 방향 +1: 클수록 좋음 / -1: 작을수록 좋음)
FEATURE_INFO: dict[str, tuple[str, int]] = {
    "mom_12_1": ("12개월-1개월 모멘텀", +1),
    "mom_6_1": ("6개월-1개월 모멘텀", +1),
    "rev_5": ("5일 단기 반전 (-5일 수익률)", +1),
    "rev_21": ("1개월 반전 (-21일 수익률)", +1),
    "vol_60": ("60일 일간 변동성", -1),
    "dist_high_252": ("52주 고가 대비 위치", +1),
    "ma_gap_20": ("20일 이동평균 이격도", +1),
    "rsi_14": ("RSI(14, Wilder)", -1),
    "volume_surge": ("거래량 5일/60일 비율 (log)", +1),
    "illiq_20": ("Amihud 비유동성 (log)", +1),
    "log_value_20": ("20일 평균 거래대금 (log)", -1),
}

ALL_FEATURES = list(FEATURE_INFO)


def wilder_rsi(close: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """표준 Wilder RSI. (기존 코드는 mean/std 비율을 RSI라고 부르는 잘못된 공식 사용)"""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    alpha = 1.0 / period
    avg_gain = gain.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - 100 / (1 + rs)
    rsi = rsi.where(avg_loss > 0, 100.0)
    return rsi.where(avg_gain.notna())


def compute_wide_features(panel: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """date x ticker 피처 행렬들. 결측(거래정지)은 전일 종가로 채우지 않는다."""
    close = to_wide(panel, "close")
    volume = to_wide(panel, "volume")
    value = to_wide(panel, "value")

    ret1 = close.pct_change(fill_method=None)
    f: dict[str, pd.DataFrame] = {}
    f["mom_12_1"] = close.shift(21) / close.shift(252) - 1
    f["mom_6_1"] = close.shift(21) / close.shift(126) - 1
    f["rev_5"] = -(close / close.shift(5) - 1)
    f["rev_21"] = -(close / close.shift(21) - 1)
    f["vol_60"] = ret1.rolling(60, min_periods=40).std()
    f["dist_high_252"] = close / close.rolling(252, min_periods=200).max() - 1
    f["ma_gap_20"] = close / close.rolling(20, min_periods=20).mean() - 1
    f["rsi_14"] = wilder_rsi(close, 14)
    vol5 = volume.rolling(5, min_periods=5).mean()
    vol60 = volume.rolling(60, min_periods=40).mean()
    f["volume_surge"] = np.log((vol5 + 1) / (vol60 + 1))
    amihud = (ret1.abs() / value.replace(0, np.nan)).rolling(20, min_periods=15).mean()
    f["illiq_20"] = np.log(amihud * 1e9 + 1e-12)
    avg_value = value.rolling(20, min_periods=15).mean()
    f["log_value_20"] = np.log(avg_value.replace(0, np.nan))
    return f


def forward_returns(panel: pd.DataFrame, horizon: int,
                    delist_return: float | None = None) -> pd.DataFrame:
    """T 신호에 대한 실현 수익률: open[T+1] → open[T+1+h].

    청산일 시가가 없으면(거래정지·상장폐지) 그 이전 마지막 가격으로 청산한 것으로 보거나
    delist_return 을 적용한다. 진입일 시가가 없으면 매수 불가 → NaN.
    """
    open_ = to_wide(panel, "open")
    close = to_wide(panel, "close")
    entry = open_.shift(-1)
    exit_ = open_.shift(-(1 + horizon))
    fwd = exit_ / entry - 1

    # 청산 가격 결측 처리: 진입 이후 마지막 유효 종가로 청산
    last_close = close.ffill().shift(-horizon)
    fallback = last_close / entry - 1
    if delist_return is not None:
        fallback = pd.DataFrame(delist_return, index=fwd.index, columns=fwd.columns)
    missing_exit = exit_.isna() & entry.notna()
    # 패널 끝부분(아직 미래가 오지 않은 날)은 청산이 아니라 '모름'이다
    future_unknown = pd.Series(np.arange(len(fwd)) >= len(fwd) - (1 + horizon), index=fwd.index)
    fwd = fwd.where(~missing_exit, fallback)
    fwd.loc[future_unknown.values] = np.nan
    return fwd


def cross_sectional_rank(wide: pd.DataFrame) -> pd.DataFrame:
    """날짜별 순위를 [-0.5, 0.5] 로. 결측은 결측 유지. 이상치에 강건."""
    r = wide.rank(axis=1, pct=True)
    n = wide.notna().sum(axis=1)
    # pct rank 는 (1/n .. 1) → 중심화
    return r.sub(0.5 + 0.5 / n.replace(0, np.nan), axis=0)


def build_dataset(panel: pd.DataFrame, features: list[str], horizon: int,
                  delist_return: float | None = None) -> pd.DataFrame:
    """long-format 데이터셋: date, ticker, <features(rank)>, fwd_ret, fwd_ret_rank."""
    unknown = [x for x in features if x not in FEATURE_INFO]
    if unknown:
        raise KeyError(f"알 수 없는 피처: {unknown}. 사용 가능: {ALL_FEATURES}")
    wide = compute_wide_features(panel)
    fwd = forward_returns(panel, horizon, delist_return)

    cols = {}
    for name in features:
        cols[name] = cross_sectional_rank(wide[name]).stack(future_stack=True)
    cols["fwd_ret"] = fwd.stack(future_stack=True)
    cols["fwd_ret_rank"] = cross_sectional_rank(fwd).stack(future_stack=True)
    ds = pd.DataFrame(cols)
    ds.index.names = ["date", "ticker"]
    ds = ds.reset_index()
    # 피처가 하나도 없는 행 제거 (상장 전/폐지 후 빈 칸)
    return ds.dropna(subset=features, how="all").reset_index(drop=True)
