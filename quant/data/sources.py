"""외부 데이터 소스 (선택 의존성: pykrx, finance-datareader).

권장: `fetch_pykrx_market` — 거래일마다 **그날 상장된 전 종목** 스냅샷을 받는다.
  → 이후 상장폐지된 종목도 포함되므로 생존 편향이 없다.
  (기존 코드는 '현재' 대형주 100개로 2019년부터 백테스트 → 살아남은 종목만 본 편향)

대안: `fetch_fdr` — 종목 리스트를 직접 지정. 현재 상장 종목만 받으면 생존 편향이 생기므로
  리포트에 경고가 표시된다.

네트워크가 필요하므로 단위 테스트 대상이 아니다. 받은 결과는 패널 파일로 캐시해서 재사용한다.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import pandas as pd

from .schema import adjust_with_reported_change, validate_panel

log = logging.getLogger(__name__)

_KR = {"시가": "open", "고가": "high", "저가": "low", "종가": "close",
       "거래량": "volume", "거래대금": "value", "등락률": "change", "시가총액": "mcap"}


def _yyyymmdd(d: str) -> str:
    return pd.Timestamp(d).strftime("%Y%m%d")


def fetch_pykrx_market(start: str, end: str, market: str = "ALL",
                       cache_dir: str | Path = "cache/pykrx", pause: float = 0.3) -> tuple[pd.DataFrame, pd.Series]:
    """KRX 전 종목 일별 스냅샷 → (수정주가 패널, 코스피 지수 종가).

    하루 단위로 cache_dir 에 저장하므로 중단 후 재실행하면 이어서 받는다.
    """
    try:
        from pykrx import stock
    except ImportError as e:  # pragma: no cover
        raise ImportError("pip install pykrx 가 필요합니다") from e
    from .flows import _require_login
    _require_login()   # pykrx 1.2.10+ : KRX 데이터 포털 로그인 필요

    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)

    idx = stock.get_index_ohlcv(_yyyymmdd(start), _yyyymmdd(end), "1001")
    if idx.empty:
        raise RuntimeError("코스피 지수 조회 실패 — 거래일 목록을 만들 수 없습니다 (KRX 접속/로그인 정책 확인)")
    days = [d.strftime("%Y%m%d") for d in idx.index]
    bench = idx["종가"].rename("benchmark")
    bench.index = pd.to_datetime(bench.index).normalize()

    frames = []
    for i, d in enumerate(days):
        f = cache / f"{d}.parquet"
        if f.exists():
            snap = pd.read_parquet(f)
        else:
            raw = stock.get_market_ohlcv(d, market=market)
            if raw is None or raw.empty:
                log.warning("%s 스냅샷 비어 있음 — 건너뜀", d)
                continue
            snap = raw.rename(columns=_KR).reset_index()
            snap = snap.rename(columns={snap.columns[0]: "ticker"})
            snap["date"] = pd.Timestamp(d)
            if "change" in snap.columns:
                snap["change"] = snap["change"] / 100.0
            snap.to_parquet(f, index=False)
            time.sleep(pause)
        frames.append(snap)
        if (i + 1) % 50 == 0:
            log.info("pykrx %d/%d 일 완료", i + 1, len(days))

    panel = validate_panel(pd.concat(frames, ignore_index=True))
    panel = adjust_with_reported_change(panel)
    return panel, bench


def fetch_fdr(tickers: list[str], start: str, end: str, pause: float = 0.2) -> pd.DataFrame:
    """FinanceDataReader 종목별 일봉 (생존 편향 주의)."""
    try:
        import FinanceDataReader as fdr
    except ImportError as e:  # pragma: no cover
        raise ImportError("pip install finance-datareader 가 필요합니다") from e

    frames = []
    for t in tickers:
        try:
            df = fdr.DataReader(t, start, end)
        except Exception as e:  # 네트워크/종목코드 오류는 종목 단위로 건너뛴다
            log.warning("FDR %s 실패: %s", t, e)
            continue
        if df is None or df.empty:
            continue
        df = df.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close",
                                "Volume": "volume", "Change": "change"}).reset_index()
        df = df.rename(columns={df.columns[0]: "date"})
        df["ticker"] = t
        frames.append(df[[c for c in ("date", "ticker", "open", "high", "low", "close", "volume", "change") if c in df]])
        time.sleep(pause)
    if not frames:
        raise RuntimeError("FDR 에서 받은 데이터가 없습니다")
    panel = validate_panel(pd.concat(frames, ignore_index=True))
    return adjust_with_reported_change(panel)
