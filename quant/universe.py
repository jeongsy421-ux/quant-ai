"""날짜별 투자 가능 유니버스 (point-in-time).

기존 문제
- 유니버스 = 현재 시점의 대형주 리스트 → 과거 백테스트에 생존 편향.
- 날짜 = 모든 종목이 동시에 존재하는 날의 교집합 → 신규 상장 하나 때문에 2021년 평가일이 14일로 줄어듦.
여기서는 날짜마다 그날 알 수 있는 정보로 독립적으로 자격을 판정한다(불균형 패널).
"""
from __future__ import annotations

import pandas as pd

from .config import UniverseConfig
from .data.schema import to_wide


def eligibility(panel: pd.DataFrame, cfg: UniverseConfig) -> pd.DataFrame:
    """date x ticker bool 행렬: T 종가 시점에 매수 후보가 될 수 있는가."""
    close = to_wide(panel, "close")
    value = to_wide(panel, "value")
    history = close.notna().cumsum()
    avg_value = value.rolling(20, min_periods=15).mean()
    ok = (close >= cfg.min_price) & (avg_value >= cfg.min_avg_value) & (history >= cfg.min_history)
    ok &= close.notna()
    cols = ok.columns
    if cfg.common_only:
        ok.loc[:, [c for c in cols if c.isdigit() and not c.endswith("0")]] = False
    if cfg.exclude:
        ok.loc[:, [c for c in cols if c in set(cfg.exclude)]] = False
    return ok.fillna(False).astype(bool)


def rebalance_dates(trading_days: pd.DatetimeIndex, start: str, end: str | None, horizon: int) -> pd.DatetimeIndex:
    """겹치지 않는 리밸런싱 날짜 (h 거래일 간격)."""
    days = trading_days[trading_days >= pd.Timestamp(start)]
    if end:
        days = days[days <= pd.Timestamp(end)]
    return days[::horizon]
