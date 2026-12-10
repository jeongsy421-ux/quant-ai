"""마크다운 리포트."""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd


def _pct(x, d=2) -> str:
    return "—" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x * 100:.{d}f}%"


def _num(x, d=3) -> str:
    return "—" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{d}f}"


def _perf_row(name: str, s: dict) -> str:
    if not s:
        return f"| {name} | — | — | — | — | — |"
    return (f"| {name} | {_pct(s['cagr'])} | {_pct(s['vol'])} | {_num(s['sharpe'], 2)} | "
            f"{_pct(s['mdd'])} | {_pct(s['total'], 1)} |")


def render(metrics: dict, cfg, window: tuple, final: bool, warnings: list[str]) -> str:
    start, end = window
    ic = metrics["ic"]
    lines = [
        f"# 백테스트 리포트 — {'최종 홀드아웃 검증' if final else '연구 구간'}",
        "",
        f"- 생성: {datetime.now():%Y-%m-%d %H:%M}",
        f"- 기간: {start.date()} ~ {end.date()}  (홀드아웃 시작 {cfg.research.holdout_start})",
        f"- 모델: `{cfg.model.kind}` / 피처: {', '.join(cfg.model.features or cfg.model.weights)}",
        f"- 보유: 상위 {cfg.backtest.top_n}종목, {cfg.backtest.horizon}거래일 보유, 버퍼 {cfg.backtest.buffer}",
        f"- 체결: 신호일 종가 → 익일 시가 매수 → {cfg.backtest.horizon}거래일 뒤 시가 매도",
        f"- 비용(편도): 수수료 {_pct(cfg.costs.commission, 3)}, 슬리피지 {_pct(cfg.costs.slippage, 3)}, "
        f"매도세 {_pct(cfg.costs.sell_tax, 3)}",
        "",
    ]
    if warnings:
        lines += ["## ⚠️ 경고", ""] + [f"- {w}" for w in warnings] + [""]

    passed = metrics["passed"]
    lines += [
        f"## 판정: {'✅ 합격 — 실전 소액 검증 고려 가능' if passed else '❌ 불합격 — 실전 투입 금지'}",
        "",
        "사전에 고정한 기준 (모두 충족해야 합격):",
        "",
    ]
    lines += [f"- {'✅' if ok else '❌'} {label}" for label, ok in metrics["checks"]]
    lines += [
        "",
        "## 예측력 (IC)",
        "",
        "| 평가일 수 | IC 평균 | IC 표준편차 | ICIR | t-통계량 | IC>0 비율 | 순열검정 p |",
        "|---|---|---|---|---|---|---|",
        f"| {ic['n']} | {_num(ic['mean'], 4)} | {_num(ic['std'], 4)} | {_num(ic['icir'], 3)} | "
        f"{_num(ic['t'], 2)} | {_pct(ic['hit'], 1)} | {_num(metrics['perm_p'], 4)} |",
        "",
        "### 점수 분위별 평균 기간수익률 (Q1=최저, Q5=최고)",
        "",
        "| " + " | ".join(f"Q{int(q)}" for q in metrics["quantiles"].index) + " |",
        "|" + "---|" * len(metrics["quantiles"]),
        "| " + " | ".join(_pct(v, 3) for v in metrics["quantiles"].values) + " |",
        "",
        "## 포트폴리오 성과 (롱온리, 비용 차감)",
        "",
        "| 구분 | CAGR | 변동성 | Sharpe | MDD | 누적 |",
        "|---|---|---|---|---|---|",
        _perf_row("전략 (비용 후)", metrics["strategy"]),
        _perf_row("전략 (비용 전)", metrics["strategy_gross"]),
        _perf_row("유니버스 동일가중", metrics["universe"]),
    ]
    if "benchmark" in metrics:
        lines.append(_perf_row("벤치마크 지수", metrics["benchmark"]))
    lo, hi = metrics["excess_ci"]
    lines += [
        "",
        f"- 연 초과수익(유니버스 대비, 비용 후): **{_pct(metrics['excess_ann'])}** "
        f"(95% 블록부트스트랩 CI: {_pct(lo)} ~ {_pct(hi)})",
        f"- 정보비율: {_num(metrics['info_ratio'], 2)}, 추적오차: {_pct(metrics['tracking_error'])}",
        f"- 평균 회전율(편도, 리밸런싱당): {_pct(metrics['turnover'], 1)}, 연간 비용: {_pct(metrics['cost_drag_ann'])}",
        f"- 지금까지 시도한 전략 수: {metrics['n_trials']} → Deflated Sharpe: {_num(metrics['dsr'], 3)}",
        "",
        "## 연도별",
        "",
        "| 연도 | 기간 수 | 전략(비용 후) | 유니버스 | 초과(합) | 회전율 | IC 평균 |",
        "|---|---|---|---|---|---|---|",
    ]
    for year, r in metrics["yearly"].iterrows():
        lines.append(f"| {year} | {int(r['periods'])} | {_pct(r['net'])} | {_pct(r['universe_ew'])} | "
                     f"{_pct(r['excess_sum'])} | {_pct(r['turnover'], 1)} | {_num(r['ic_mean'], 4)} |")
    lines += [
        "",
        "## 해석 가이드",
        "",
        "- IC 0.02~0.05 정도면 현실적으로 의미 있는 수준. 0 근처면 신호가 없는 것.",
        "- 비용 전엔 좋고 비용 후 나쁘면 → 보유기간을 늘리거나(horizon) 버퍼를 키워 회전율을 줄일 것.",
        "- 불합격이면 피처를 바꿔가며 다시 돌리기 전에 '왜 작동해야 하는가'를 먼저 적을 것. "
        "시도가 늘수록 DSR 기준은 엄격해진다.",
        "- 홀드아웃(`--final`)은 전략을 확정한 뒤 **단 한 번**만 연다.",
        "",
    ]
    return "\n".join(lines)


def equity_frame(periods: pd.DataFrame) -> pd.DataFrame:
    df = periods[["date", "net", "gross", "universe_ew"]].copy()
    for c in ("net", "gross", "universe_ew"):
        df[f"{c}_wealth"] = (1 + df[c].fillna(0)).cumprod()
    return df
