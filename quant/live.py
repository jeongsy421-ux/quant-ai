"""실전 신호: 가장 최근 거래일 기준 매수 후보와 주문 수량.

- 백테스트와 **같은 코드 경로**(피처·유니버스·모델·버퍼)를 쓴다. (기존: 대시보드 신호 로직과
  검증 로직이 서로 달라서, 검증한 전략과 실제로 보여주는 신호가 다른 것이었다)
- 정수 주식 수와 남는 현금을 계산한다. 200만원 / 10종목이면 고가주는 1주도 못 살 수 있다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

from .config import Config
from .models import model_features
from .pipeline import prepare
from .portfolio import market_exposure, select_with_buffer
from .walkforward import fit_latest


@dataclass
class Order:
    ticker: str
    rank: int
    score: float
    price: float
    shares: int
    amount: float


def latest_signal(panel: pd.DataFrame, cfg: Config, holdings: list[str] | None = None,
                  asof: str | None = None) -> dict:
    prep = prepare(panel, cfg)
    days = prep.trading_days
    d = pd.Timestamp(asof) if asof else days[-1]
    if d not in days:
        d = days[days <= d][-1]
    model = fit_latest(prep.dataset, prep.elig_long, d, days, cfg)

    elig_today = prep.elig.loc[d]
    eligible = elig_today[elig_today].index
    if len(eligible) == 0:
        raise RuntimeError(f"{d.date()} 에 투자가능 종목이 없습니다 (데이터/유니버스 조건 확인)")
    feats = model_features(cfg.model)
    rows = prep.dataset[prep.dataset["date"] == d].set_index("ticker").reindex(eligible)
    stale = [f for f in feats if rows[f].notna().mean() < cfg.research.min_feature_coverage]
    if stale:
        raise RuntimeError(f"{d.date()} 기준 피처 데이터가 비어 있습니다: {stale}. "
                           "수급·공시를 최신 거래일까지 다시 받으세요 (결측을 중립값으로 쓰면 신호가 왜곡됨).")
    rows = rows.dropna(subset=feats, how="all")
    rows = rows.assign(score=model.predict(rows[model_features(cfg.model)])).sort_values("score", ascending=False)

    exposure = market_exposure(prep.regime_index, d, cfg)
    ranked = rows.index.tolist()
    picks = select_with_buffer(ranked, set(holdings or []), cfg.backtest.top_n, cfg.backtest.buffer) if exposure > 0 else []

    close = prep.panel[prep.panel["date"] == d].set_index("ticker")["close"]
    budget = cfg.backtest.capital * exposure / cfg.backtest.top_n
    orders, spent = [], 0.0
    for t in picks:
        price = float(close[t])
        shares = int(math.floor(budget / price))
        orders.append(Order(t, ranked.index(t) + 1, float(rows.loc[t, "score"]), price, shares, shares * price))
        spent += shares * price

    sells = sorted(set(holdings or []) - set(picks))
    return {
        "asof": str(d.date()),
        "model": cfg.model.kind,
        "exposure": exposure,
        "universe_size": int(len(rows)),
        "orders": [o.__dict__ for o in orders],
        "sell": sells,
        "cash_left": cfg.backtest.capital - spent,
        "unfilled": [o.ticker for o in orders if o.shares == 0],
        "next_rebalance_after_days": cfg.backtest.horizon,
        "note": "신호는 종가 기준. 다음 거래일 시가에 주문하는 것을 전제로 검증되었다.",
    }


def render_signal(sig: dict) -> str:
    lines = [
        f"# 매매 신호 — {sig['asof']} 종가 기준",
        "",
        f"- 모델: `{sig['model']}`, 투자가능 종목 수: {sig['universe_size']}, 시장 노출: {sig['exposure'] * 100:.0f}%",
        f"- 실행: 다음 거래일 **시가**에 주문, {sig['next_rebalance_after_days']}거래일 뒤 재평가",
        "",
        "| 순위 | 종목 | 점수 | 종가 | 수량 | 금액 |",
        "|---|---|---|---|---|---|",
    ]
    for o in sig["orders"]:
        lines.append(f"| {o['rank']} | {o['ticker']} | {o['score']:.3f} | {o['price']:,.0f} | "
                     f"{o['shares']} | {o['amount']:,.0f} |")
    lines += ["", f"- 매도 대상(보유 중이나 탈락): {', '.join(sig['sell']) or '없음'}",
              f"- 남는 현금: {sig['cash_left']:,.0f}원"]
    if sig["unfilled"]:
        lines.append(f"- ⚠️ 예산 부족으로 1주도 못 사는 종목: {', '.join(sig['unfilled'])} "
                     "(top_n 을 줄이거나 자본을 늘려야 백테스트와 같은 분산이 됨)")
    lines += ["", "> 백테스트 판정이 '불합격'인 전략의 신호는 참고용일 뿐 매매 근거가 될 수 없다.", ""]
    return "\n".join(lines)
