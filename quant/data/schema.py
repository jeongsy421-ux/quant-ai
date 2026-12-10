"""패널 데이터 스키마.

모든 데이터 소스는 아래 long-format 패널로 변환된다.

    date(datetime64) | ticker(str) | open | high | low | close | volume | value | [change] | [mcap]

- 가격은 **수정주가**여야 한다 (액면분할 등으로 인한 가짜 수익률 방지).
- value 는 거래대금(원). 없으면 close*volume 으로 근사.
- 상장폐지 종목도 상장 기간 동안은 패널에 있어야 생존 편향이 없다.

기존 코드의 문제: 지표 워밍업 구간을 `fillna(0)`으로 채워 MA5=0, RSI=0, 미래수익률=0 같은
가짜 값이 학습 데이터에 들어갔다. 여기서는 결측을 결측 그대로 둔다.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

REQUIRED = ["date", "ticker", "open", "high", "low", "close", "volume"]
PRICE_COLS = ["open", "high", "low", "close"]


def normalize_ticker(t: object) -> str:
    s = str(t).strip().upper()
    for suffix in (".KS", ".KQ", "_KS", "_KQ"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    return s.zfill(6) if s.isdigit() else s


def validate_panel(df: pd.DataFrame) -> pd.DataFrame:
    """스키마를 검사하고 정렬·중복 제거된 사본을 반환한다."""
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"패널에 필수 컬럼이 없습니다: {missing}")

    out = df.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.tz_localize(None).dt.normalize()
    out["ticker"] = out["ticker"].map(normalize_ticker)
    num_cols = [c for c in PRICE_COLS + ["volume", "value", "change", "mcap"] if c in out.columns]
    out[num_cols] = out[num_cols].apply(pd.to_numeric, errors="coerce")
    if "value" not in out.columns:
        out["value"] = out["close"] * out["volume"]

    # 거래정지일(시가 0 등)은 가격을 결측으로 둔다 — 0원 체결은 불가능하다.
    bad_price = (out[PRICE_COLS] <= 0).any(axis=1)
    if bad_price.any():
        out.loc[bad_price, PRICE_COLS] = np.nan
    out.loc[out["volume"] < 0, "volume"] = np.nan

    before = len(out)
    out = out.drop_duplicates(["date", "ticker"], keep="last")
    if len(out) != before:
        log.warning("중복 (date, ticker) %d행 제거", before - len(out))
    return out.sort_values(["ticker", "date"]).reset_index(drop=True)


def adjust_with_reported_change(df: pd.DataFrame, tol: float = 0.003) -> pd.DataFrame:
    """거래소 공시 등락률(`change`, 소수)로 기업행위(분할·병합·증자) 가격 단절을 보정한다.

    거래소 등락률은 기준가(권리락 등 반영) 대비라서 분할일에도 실제 수익률을 준다.
    단순 종가비와 등락률이 tol 이상 다른 날만 등락률을 채택하고(반올림 오차 누적 방지),
    최신 가격이 실제 가격과 같도록 과거 가격을 역산 조정한다.
    """
    if "change" not in df.columns:
        return df
    out = df.sort_values(["ticker", "date"]).copy()
    raw_ret = out.groupby("ticker")["close"].pct_change()
    rep = out["change"]
    use_rep = rep.notna() & raw_ret.notna() & ((raw_ret - rep).abs() > tol)
    ret = raw_ret.where(~use_rep, rep)
    n = int(use_rep.sum())
    if n:
        log.info("기업행위 보정 %d건 적용", n)

    # 조정계수: 각 단절일 이전 가격에 (실제 수익률 기준 종가 / 원래 종가) 비율을 누적 적용
    gap = (1 + ret) / (1 + raw_ret)          # 단절일이 아니면 1
    gap = gap.where(use_rep, 1.0).fillna(1.0)
    # 단절일 t의 gap 은 t-1 이전 가격 전체에 곱해야 한다 → 뒤에서부터 누적곱 후 한 칸 당김
    rev_cum = gap.iloc[::-1].groupby(out["ticker"].iloc[::-1]).cumprod().iloc[::-1]
    factor = rev_cum.groupby(out["ticker"]).shift(-1).fillna(1.0)
    # 위 factor 는 t+1 이후 단절들의 곱 = t 시점 가격에 곱할 값의 역수
    for c in PRICE_COLS:
        out[c] = out[c] / factor
    out["volume"] = out["volume"] * factor
    return out.reset_index(drop=True)


def to_wide(panel: pd.DataFrame, col: str) -> pd.DataFrame:
    """date x ticker 와이드 행렬."""
    return panel.pivot(index="date", columns="ticker", values=col).sort_index()


def coverage_report(panel: pd.DataFrame) -> pd.DataFrame:
    """연도별 종목 수·결측 비율. 피처가 특정 기간에만 존재하는지(예: KIS 수급은 최근 30일만) 점검용."""
    p = panel.copy()
    p["year"] = p["date"].dt.year
    cols = [c for c in p.columns if c not in {"date", "ticker", "year"}]
    rows = []
    for year, g in p.groupby("year"):
        row = {"year": year, "tickers": g["ticker"].nunique(), "days": g["date"].nunique()}
        for c in cols:
            if pd.api.types.is_numeric_dtype(g[c]):
                row[f"{c}_na%"] = round(100 * g[c].isna().mean(), 1)
        rows.append(row)
    return pd.DataFrame(rows)
