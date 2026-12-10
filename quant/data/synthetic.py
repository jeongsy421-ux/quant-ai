"""합성 시장 데이터 — 파이프라인 자체를 검증하기 위한 용도.

- alpha=0  : 어떤 전략도 유의하면 안 된다 (위양성 검사)
- alpha>0  : 과거 12-1 모멘텀이 미래 수익률을 약하게 예측하도록 심어 둔다 (검출력 검사)
신규 상장·상장폐지·거래정지도 섞어 불균형 패널 처리까지 확인한다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def make_market(n_tickers: int = 80, n_days: int = 1500, alpha: float = 0.0,
                seed: int = 0, start: str = "2015-01-02") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n_days)
    market = rng.normal(0.0003, 0.010, n_days)
    beta = rng.uniform(0.6, 1.4, n_tickers)
    idio_vol = rng.uniform(0.012, 0.030, n_tickers)

    # 느리게 변하는 종목별 '추세' 상태 — 모멘텀 알파의 원천
    drift = np.zeros((n_days, n_tickers))
    state = rng.normal(0, 1, n_tickers)
    for t in range(n_days):
        state = 0.995 * state + np.sqrt(1 - 0.995 ** 2) * rng.normal(0, 1, n_tickers)
        drift[t] = state
    rets = (market[:, None] * beta[None, :]
            + rng.normal(0, 1, (n_days, n_tickers)) * idio_vol[None, :]
            + alpha * 0.001 * drift)

    close = 10_000 * np.exp(np.cumsum(rets, axis=0))
    gap = rng.normal(0, 0.004, (n_days, n_tickers))
    open_ =np.r_[close[:1], close[:-1]] * np.exp(rets * 0.3 + gap)  # 전일 종가 근처에서 시가 형성
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, (n_days, n_tickers))))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, (n_days, n_tickers))))
    volume = rng.lognormal(12, 0.6, (n_days, n_tickers)).round()

    frames = []
    for j in range(n_tickers):
        # 20% 는 중간에 상장, 10% 는 중간에 상장폐지
        lo = int(rng.integers(0, n_days // 2)) if j % 5 == 0 else 0
        hi = int(rng.integers(n_days // 2, n_days)) if j % 10 == 3 else n_days
        sl = slice(lo, hi)
        df = pd.DataFrame({
            "date": dates[sl], "ticker": f"{(j + 10000) * 10:06d}",
            "open": open_[sl, j], "high": high[sl, j], "low": low[sl, j],
            "close": close[sl, j], "volume": volume[sl, j],
        })
        # 드문 거래정지일
        halt = rng.random(len(df)) < 0.002
        df.loc[halt, ["open", "high", "low", "close"]] = np.nan
        df.loc[halt, "volume"] = 0
        frames.append(df)
    panel = pd.concat(frames, ignore_index=True)
    panel["value"] = panel["close"] * panel["volume"]
    return panel
