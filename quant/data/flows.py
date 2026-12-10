"""투자자별 수급(외국인·기관 순매수대금) — KRX, 과거 전 기간.

기존 문제: KIS 투자자 API 는 최근 구간만 주기 때문에 과거 구간이 0으로 채워졌고,
학습 기간(대부분 0)과 최근 기간(실제 값)의 분포가 달라 피처가 무의미했다.

여기서는 KRX 에서 **거래일마다 전 종목** 순매수대금을 받는다.
- 받은 날짜(coverage)에서 목록에 없는 종목 = 순매수 0 (실제로 0)
- 받지 않은 날짜 = 결측 (0으로 채우지 않는다)

KRX 데이터 포털은 로그인이 필요하다: 환경변수 KRX_ID, KRX_PW (pykrx 가 읽음).
공개 시점: 장 마감 후 당일 저녁 → T 신호에 쓰고 T+1 시가에 체결하므로 미래 참조 없음.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import pandas as pd

from .schema import normalize_ticker

log = logging.getLogger(__name__)

INVESTORS = {"foreign_net": "외국인", "inst_net": "기관합계"}
FLOW_COLUMNS = list(INVESTORS)


def _require_login() -> None:
    if not (os.getenv("KRX_ID") and os.getenv("KRX_PW")):
        raise RuntimeError(
            "KRX 로그인 정보가 없습니다. KRX 데이터 포털(data.krx.co.kr) 계정의 "
            "KRX_ID, KRX_PW 환경변수를 설정하세요 (.env 에 두면 자동으로 읽습니다)."
        )


def parse_net_purchases(raw: pd.DataFrame) -> pd.Series:
    """pykrx 순매수 표 → ticker 인덱스의 순매수거래대금(원)."""
    if raw is None or raw.empty or "순매수거래대금" not in raw.columns:
        return pd.Series(dtype=float)
    s = pd.to_numeric(raw["순매수거래대금"], errors="coerce")
    s.index = [normalize_ticker(t) for t in raw.index]
    return s.groupby(level=0).sum()


def fetch_krx_flows(dates: list[pd.Timestamp], markets: tuple[str, ...] = ("KOSPI", "KOSDAQ"),
                    cache_dir: str | Path = "cache/flows", pause: float = 0.3,
                    fetcher=None) -> pd.DataFrame:
    """반환: date, ticker, foreign_net, inst_net (해당 날짜에 받은 전 종목).

    fetcher(date_str, market, investor) -> DataFrame 은 테스트용 주입점.
    하루 단위 캐시: 중단 후 재실행하면 이어서 받는다. 빈 응답(휴장·로그인 실패)은 캐시하지 않는다.
    """
    if fetcher is None:
        _require_login()
        from pykrx import stock
        fetcher = stock.get_market_net_purchases_of_equities

    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    frames = []
    for i, d in enumerate(sorted(pd.DatetimeIndex(dates))):
        ds = d.strftime("%Y%m%d")
        f = cache / f"{ds}.parquet"
        if f.exists():
            frames.append(pd.read_parquet(f))
            continue
        cols = {}
        for col, investor in INVESTORS.items():
            parts = [parse_net_purchases(fetcher(ds, ds, m, investor)) for m in markets]
            cols[col] = pd.concat(parts) if parts else pd.Series(dtype=float)
            time.sleep(pause)
        day = pd.DataFrame(cols)
        if day.empty:
            log.warning("%s 수급 응답 없음 — 건너뜀 (휴장일 또는 로그인 문제)", ds)
            continue
        day = day.fillna(0.0).rename_axis("ticker").reset_index()
        day.insert(0, "date", d)
        day.to_parquet(f, index=False)
        frames.append(day)
        if (i + 1) % 50 == 0:
            log.info("수급 %d/%d 일 완료", i + 1, len(dates))
    if not frames:
        raise RuntimeError("받은 수급 데이터가 없습니다")
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    return out


def merge_flows(panel: pd.DataFrame, flows: pd.DataFrame) -> pd.DataFrame:
    """패널에 수급 컬럼 추가. 수급을 받은 날짜는 없는 종목=0, 받지 않은 날짜=결측."""
    covered = set(pd.to_datetime(flows["date"]).dt.normalize())
    out = panel.drop(columns=[c for c in FLOW_COLUMNS if c in panel.columns])
    out = out.merge(flows[["date", "ticker", *FLOW_COLUMNS]], on=["date", "ticker"], how="left")
    in_cov = out["date"].isin(covered)
    for c in FLOW_COLUMNS:
        out.loc[in_cov, c] = out.loc[in_cov, c].fillna(0.0)
    return out
