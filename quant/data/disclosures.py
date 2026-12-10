"""DART 공시 이벤트 — 과거 전 기간을 확보할 수 있는 '뉴스' 대체 데이터.

왜 뉴스 기사가 아니라 공시인가
- 네이버 뉴스 검색 API 는 질의당 최근 1,000건까지만 주고 날짜 지정이 안 된다 → 과거 백테스트 불가.
  과거가 없는 피처를 넣으면 기존처럼 학습 구간이 전부 0이 된다.
- 공시는 기업 뉴스의 1차 출처이고, OpenDART 로 2000년대부터 접수일과 함께 받을 수 있다.

시점: 접수일 T 의 공시는 장중·장후 모두 T+1 시가 이전에 공개된다 → T 신호, T+1 시가 체결과 정합.
API 키: OpenDART 인증키를 환경변수 DART_API_KEY 로 (조회 한도 일 20,000건).
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

DART_LIST_URL = "https://opendart.fss.or.kr/api/list.json"
# B=주요사항보고(증자·자사주·사채), I=거래소공시(공급계약·잠정실적·지정/관리)
DEFAULT_TYPES = ("B", "I")

# 이벤트 분류: (컬럼, 공시명 정규식). 공시명의 공백·가운뎃점 표기 차이를 흡수하도록 공백 제거 후 매칭.
EVENT_RULES: list[tuple[str, str]] = [
    ("disc_buyback", r"자기주식(취득|취득신탁계약체결)결정|주식소각결정"),
    ("disc_dilution", r"유상증자결정|전환사채권발행결정|신주인수권부사채권발행결정|교환사채권발행결정"),
    ("disc_contract", r"단일판매[ㆍ·.]?공급계약체결"),
    ("disc_bonus", r"무상증자결정"),
    ("disc_earnings", r"영업\(잠정\)실적|매출액또는손익구조"),
    ("disc_risk", r"불성실공시법인|관리종목지정|횡령[ㆍ·.]?배임|상장적격성실질심사|감사의견|"
                  r"회생절차|파산|최대주주변경|소송등의제기"),
]
EVENT_COLUMNS = [c for c, _ in EVENT_RULES] + ["disc_any"]

_CORRECTION = re.compile(r"^\[(기재정정|첨부정정|첨부추가|변경등록|연장결정|발행조건확정)\]")


def classify(report_nm: str) -> list[str]:
    """공시명 → 이벤트 컬럼 목록. 정정공시는 새 사건이 아니므로 제외."""
    name = str(report_nm).strip()
    if _CORRECTION.match(name):
        return []
    compact = re.sub(r"\s+", "", name)
    hits = [col for col, pat in EVENT_RULES if re.search(pat, compact)]
    return hits + ["disc_any"]


def _get(session, params: dict, retries: int = 4) -> dict:
    for k in range(retries):
        try:
            r = session.get(DART_LIST_URL, params=params, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # 네트워크 일시 오류 재시도
            if k == retries - 1:
                raise
            log.warning("DART 재시도 %d: %s", k + 1, e)
            time.sleep(2 ** k)
    return {}


def fetch_dart_disclosures(start: str, end: str, api_key: str | None = None,
                           types: tuple[str, ...] = DEFAULT_TYPES,
                           cache_dir: str | Path = "cache/dart", pause: float = 0.15,
                           session=None) -> pd.DataFrame:
    """반환: date, ticker, report_nm, rcept_no, corp_cls (코스피 Y / 코스닥 K 만).

    corp_code 없이 전체 검색은 기간이 3개월로 제한되어 월 단위로 끊어 받는다. 월 단위 캐시.
    """
    api_key = api_key or os.getenv("DART_API_KEY")
    if not api_key:
        raise RuntimeError("OpenDART 인증키가 없습니다. 환경변수 DART_API_KEY 를 설정하세요.")
    if session is None:
        import requests
        session = requests.Session()

    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    months = pd.period_range(pd.Timestamp(start), pd.Timestamp(end), freq="M")
    frames = []
    for m in months:
        lo = max(m.start_time, pd.Timestamp(start)).strftime("%Y%m%d")
        hi = min(m.end_time, pd.Timestamp(end)).strftime("%Y%m%d")
        complete = m.end_time.normalize() < pd.Timestamp.today().normalize()
        f = cache / f"{lo}_{hi}.parquet"
        if f.exists():
            frames.append(pd.read_parquet(f))
            continue
        rows = []
        for ty in types:
            page, total = 1, 1
            while page <= total:
                js = _get(session, {"crtfc_key": api_key, "bgn_de": lo, "end_de": hi,
                                    "pblntf_ty": ty, "page_no": page, "page_count": 100})
                status = js.get("status")
                if status == "013":      # 조회 결과 없음
                    break
                if status != "000":
                    raise RuntimeError(f"DART 오류 {status}: {js.get('message')}")
                rows.extend(js.get("list", []))
                total = int(js.get("total_page", 1))
                page += 1
                time.sleep(pause)
        month = pd.DataFrame(rows, columns=["rcept_dt", "stock_code", "report_nm", "rcept_no", "corp_cls"]) \
            if rows else pd.DataFrame(columns=["rcept_dt", "stock_code", "report_nm", "rcept_no", "corp_cls"])
        month = month[month["corp_cls"].isin(["Y", "K"]) & month["stock_code"].astype(str).str.strip().ne("")]
        month = month.drop_duplicates("rcept_no")
        if complete:
            month.to_parquet(f, index=False)   # 아직 끝나지 않은 달은 캐시하지 않는다
        frames.append(month)
        log.info("DART %s~%s: %d건", lo, hi, len(month))

    out = pd.concat(frames, ignore_index=True)
    out = out.rename(columns={"rcept_dt": "date", "stock_code": "ticker"})
    out["date"] = pd.to_datetime(out["date"], format="%Y%m%d")
    out["ticker"] = out["ticker"].astype(str).str.zfill(6)
    out.attrs["coverage"] = (str(pd.Timestamp(start).date()), str(pd.Timestamp(end).date()))
    return out[["date", "ticker", "report_nm", "rcept_no", "corp_cls"]]


def event_counts(disc: pd.DataFrame) -> pd.DataFrame:
    """공시 목록 → date, ticker, 이벤트별 건수."""
    rows = []
    for d, t, nm in disc[["date", "ticker", "report_nm"]].itertuples(index=False):
        for col in classify(nm):
            rows.append((d, t, col))
    if not rows:
        return pd.DataFrame(columns=["date", "ticker", *EVENT_COLUMNS])
    ev = pd.DataFrame(rows, columns=["date", "ticker", "event"])
    out = ev.pivot_table(index=["date", "ticker"], columns="event", aggfunc="size", fill_value=0)
    return out.reindex(columns=EVENT_COLUMNS, fill_value=0).reset_index()


def merge_disclosures(panel: pd.DataFrame, disc: pd.DataFrame,
                      coverage: tuple[str, str] | None = None) -> pd.DataFrame:
    """패널에 이벤트 건수 컬럼 추가.

    공시는 비거래일(주말)에도 접수되므로 다음 거래일로 이월한다.
    수집 기간(coverage) 안의 '공시 없음'은 0, 기간 밖은 결측.
    """
    coverage = coverage or disc.attrs.get("coverage")
    if coverage is None:
        coverage = (str(disc["date"].min().date()), str(disc["date"].max().date()))
    lo, hi = pd.Timestamp(coverage[0]), pd.Timestamp(coverage[1])

    days = pd.DatetimeIndex(sorted(panel["date"].unique()))
    ev = event_counts(disc)
    if len(ev):
        pos = days.searchsorted(pd.to_datetime(ev["date"]), side="left")
        ev = ev[pos < len(days)].copy()
        ev["date"] = days[pos[pos < len(days)]]
        ev = ev.groupby(["date", "ticker"], as_index=False)[EVENT_COLUMNS].sum()

    out = panel.drop(columns=[c for c in EVENT_COLUMNS if c in panel.columns])
    out = out.merge(ev, on=["date", "ticker"], how="left")
    in_cov = (out["date"] >= lo) & (out["date"] <= hi)
    for c in EVENT_COLUMNS:
        out[c] = out[c].astype(float)
        out.loc[in_cov, c] = out.loc[in_cov, c].fillna(0.0)
        out.loc[~in_cov, c] = float("nan")
    return out
