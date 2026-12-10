"""롱온리 포트폴리오 백테스트 (실계좌와 같은 조건).

기존 문제
- 평가가 롱숏(L-S) 스프레드 기준이었으나 실제 운용은 200만원 개인 계좌(공매도 불가, 롱온리).
- 비용: 롱숏 4개 레그 거래에 0.3%만 차감, 회전율 무시(매번 전량 교체 가정도 아님).
- legacy backtester.py: 신호와 같은 봉 종가에 체결, 매번 전액 매수, RSI 파라미터를 같은 데이터로 그리드서치.

여기서는
- 신호 T 종가 → T+1 시가 체결 → T+1+h 시가 청산 (다음 리밸런싱의 체결가와 동일)
- 실제 회전율(가중치 변화량)에 매수/매도 비용을 따로 부과 (매도 시 증권거래세)
- 보유 종목 버퍼로 불필요한 교체를 줄임
- 진입 불가(거래정지) 종목 비중은 현금으로 둔다 (다른 종목으로 대체하는 미래 참조 방지)
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import Config


@dataclass
class BacktestResult:
    periods: pd.DataFrame          # 리밸런싱 기간별 수익·회전율·비용·벤치마크
    holdings: pd.DataFrame         # date, ticker, weight, fwd_ret
    scored: pd.DataFrame           # date, ticker, score, fwd_ret (IC 계산용)


def select_with_buffer(ranked: list[str], current: set[str], top_n: int, buffer: float) -> list[str]:
    """현재 보유 중 순위 top_n*buffer 이내는 유지, 나머지는 상위부터 채움."""
    keep_limit = int(np.floor(top_n * buffer))
    keep = [t for t in ranked[:keep_limit] if t in current][:top_n]
    picks = list(keep)
    for t in ranked:
        if len(picks) >= top_n:
            break
        if t not in picks:
            picks.append(t)
    return picks


def market_exposure(regime_index: pd.Series | None, d: pd.Timestamp, cfg: Config) -> float:
    if not cfg.regime.enabled or regime_index is None:
        return 1.0
    hist = regime_index.loc[:d].dropna()
    if len(hist) < cfg.regime.ma_days:
        return 1.0
    ma = hist.iloc[-cfg.regime.ma_days:].mean()
    return 1.0 if hist.iloc[-1] >= ma else cfg.regime.exposure_off


def run_backtest(scores: pd.DataFrame, fwd: pd.DataFrame, elig: pd.DataFrame, cfg: Config,
                 regime_index: pd.Series | None = None,
                 benchmark: pd.Series | None = None) -> BacktestResult:
    """scores: date,ticker,score / fwd: date x ticker 실현수익률 / elig: date x ticker bool."""
    bt, c = cfg.backtest, cfg.costs
    buy_cost = c.commission + c.slippage
    sell_cost = c.commission + c.sell_tax + c.slippage

    fwd_long = fwd.stack(future_stack=True).rename("fwd_ret")
    scored = scores.merge(fwd_long.reset_index().rename(columns={"level_0": "date", "level_1": "ticker"}),
                          on=["date", "ticker"], how="left")

    dates = sorted(scored["date"].unique())
    drift_w: dict[str, float] = {}   # 직전 기간 말 (가격 변동 반영된) 비중
    rows, hold_rows = [], []
    for d in dates:
        day = scored[scored["date"] == d]
        if day["fwd_ret"].isna().all():
            break  # 아직 결과가 나오지 않은 미래 구간
        ranked = day.sort_values("score", ascending=False)["ticker"].tolist()
        exposure = market_exposure(regime_index, d, cfg)
        picks = select_with_buffer(ranked, set(drift_w), bt.top_n, bt.buffer) if exposure > 0 else []
        target = {t: exposure / bt.top_n for t in picks}

        names = set(target) | set(drift_w)
        buys = sum(max(target.get(t, 0.0) - drift_w.get(t, 0.0), 0.0) for t in names)
        sells = sum(max(drift_w.get(t, 0.0) - target.get(t, 0.0), 0.0) for t in names)
        cost = buys * buy_cost + sells * sell_cost

        r = day.set_index("ticker")["fwd_ret"]
        gross = 0.0
        end_val: dict[str, float] = {}
        for t, w in target.items():
            rt = r.get(t, np.nan)
            if pd.isna(rt):
                continue  # 체결 불가 → 현금
            gross += w * rt
            end_val[t] = w * (1 + rt)
            hold_rows.append((d, t, w, rt))
        invested = sum(w for t, w in target.items() if t in end_val)
        cash = 1.0 - invested
        total_end = cash + sum(end_val.values())
        drift_w = {t: v / total_end for t, v in end_val.items()}

        # 벤치마크 1: 같은 날 투자가능 유니버스 동일가중 (비용 미차감)
        el = elig.loc[d] if d in elig.index else pd.Series(dtype=bool)
        uni = fwd.loc[d, el[el].index].dropna() if d in fwd.index else pd.Series(dtype=float)
        rows.append({
            "date": d, "n_holdings": len(end_val), "exposure": exposure,
            "gross": gross, "cost": cost, "net": gross - cost,
            "turnover": (buys + sells) / 2, "universe_ew": uni.mean() if len(uni) else np.nan,
            "universe_n": len(uni),
        })

    periods = pd.DataFrame(rows)
    if benchmark is not None and len(periods):
        b = benchmark.sort_index()
        idx = periods["date"]
        nxt = list(idx.iloc[1:]) + [None]
        bench_ret = []
        for d0, d1 in zip(idx, nxt):
            s = b.loc[d0:d1] if d1 is not None else b.loc[d0:].iloc[: bt.horizon + 1]
            bench_ret.append(s.iloc[-1] / s.iloc[0] - 1 if len(s) > 1 else np.nan)
        periods["benchmark"] = bench_ret
    holdings = pd.DataFrame(hold_rows, columns=["date", "ticker", "weight", "fwd_ret"])
    return BacktestResult(periods=periods, holdings=holdings, scored=scored)
