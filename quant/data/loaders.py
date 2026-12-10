"""로컬 파일 입출력 (네트워크 없음)."""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pandas as pd

from .schema import normalize_ticker, validate_panel

log = logging.getLogger(__name__)

_COLMAP = {
    "date": "date", "Date": "date", "날짜": "date", "일자": "date",
    "Open": "open", "시가": "open", "open": "open",
    "High": "high", "고가": "high", "high": "high",
    "Low": "low", "저가": "low", "low": "low",
    "Close": "close", "종가": "close", "close": "close",
    "Volume": "volume", "거래량": "volume", "volume": "volume",
    "Value": "value", "거래대금": "value", "value": "value",
    "Change": "change", "change": "change",
    "Marcap": "mcap", "시가총액": "mcap", "mcap": "mcap",
}


def load_panel(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"패널 파일이 없습니다: {path}\n"
            "  먼저 `python -m quant fetch ...` 로 데이터를 받거나 "
            "`python -m quant import-csv <폴더>` 로 CSV를 가져오세요."
        )
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path, dtype={"ticker": str})
    return validate_panel(df)


def save_panel(panel: pd.DataFrame, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".parquet":
        panel.to_parquet(path, index=False)
    else:
        panel.to_csv(path, index=False)
    return path


def _read_ohlcv_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig")
    df = df.rename(columns={c: _COLMAP[c] for c in df.columns if c in _COLMAP})
    keep = [c for c in ("date", "open", "high", "low", "close", "volume", "value", "change", "mcap") if c in df.columns]
    return df[keep]


_TICKER_RE = re.compile(r"^stock_(\d{6})(?:_K[SQ])?_(\d{8})$")


def load_csv_dir(directory: str | Path) -> pd.DataFrame:
    """종목별 OHLCV CSV 폴더를 패널로 변환.

    지원 파일명:
      - `005930.csv`                       (일반)
      - `stock_005930_20260520.csv`        (legacy 캐시; 같은 종목이 여러 날짜면 최신 파일 사용)
      - `stock_005930_KS_20260426.csv`
    지수(^KS11), 환율(USDKRW=X) 파일은 무시한다.
    legacy 캐시의 MA/RSI 등 파생 컬럼은 0으로 오염되어 있으므로 버리고 OHLCV 만 쓴다.
    """
    directory = Path(directory)
    chosen: dict[str, tuple[str, Path]] = {}
    for p in sorted(directory.glob("*.csv")):
        m = _TICKER_RE.match(p.stem)
        if m:
            ticker, stamp = m.group(1), m.group(2)
        elif p.stem.isdigit() and len(p.stem) == 6:
            ticker, stamp = p.stem, ""
        else:
            continue
        if ticker not in chosen or stamp > chosen[ticker][0]:
            chosen[ticker] = (stamp, p)

    frames = []
    for ticker, (_, p) in chosen.items():
        df = _read_ohlcv_csv(p)
        if "date" not in df.columns or "close" not in df.columns:
            log.warning("건너뜀(컬럼 부족): %s", p.name)
            continue
        df["ticker"] = normalize_ticker(ticker)
        frames.append(df)
    if not frames:
        raise ValueError(f"{directory} 에서 읽을 수 있는 종목 CSV가 없습니다")
    panel = validate_panel(pd.concat(frames, ignore_index=True))
    log.info("CSV %d종목, %d행 로드", panel["ticker"].nunique(), len(panel))
    return panel


def load_benchmark(path: str | Path) -> pd.Series:
    df = pd.read_csv(path, encoding="utf-8-sig")
    df = df.rename(columns={c: _COLMAP.get(c, c) for c in df.columns})
    s = pd.Series(pd.to_numeric(df["close"], errors="coerce").values,
                  index=pd.to_datetime(df["date"]).dt.normalize(), name="benchmark")
    return s.sort_index().dropna()


def attach_extras(panel: pd.DataFrame, flows_path: str = "", disclosures_path: str = "") -> pd.DataFrame:
    """설정에 지정된 수급·공시 데이터를 패널에 합친다."""
    if flows_path:
        from .flows import merge_flows
        flows = pd.read_parquet(flows_path)
        panel = merge_flows(panel, flows)
        log.info("수급 결합: %s ~ %s", flows["date"].min().date(), flows["date"].max().date())
    if disclosures_path:
        from .disclosures import merge_disclosures
        disc = pd.read_parquet(disclosures_path)
        cov_path = Path(disclosures_path).with_suffix(".coverage")
        coverage = tuple(cov_path.read_text().split()) if cov_path.exists() else None
        panel = merge_disclosures(panel, disc, coverage)
        log.info("공시 결합: %d건, 기간 %s", len(disc), coverage)
    return panel
