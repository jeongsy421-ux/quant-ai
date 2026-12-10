from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant.data import adjust_with_reported_change, load_csv_dir, validate_panel
from quant.data.schema import normalize_ticker

REPO = Path(__file__).resolve().parents[1]


def test_normalize_ticker():
    assert normalize_ticker("5930") == "005930"
    assert normalize_ticker("005930.KS") == "005930"
    assert normalize_ticker("035720_KQ") == "035720"


def test_validate_marks_zero_prices_missing_and_dedupes():
    df = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-02", "2024-01-03"],
        "ticker": ["5930", "5930", "5930"],
        "open": [100, 101, 0], "high": [100, 101, 0], "low": [100, 101, 0],
        "close": [100, 101, 0], "volume": [10, 10, 0],
    })
    out = validate_panel(df)
    assert len(out) == 2
    assert out["close"].iloc[0] == 101          # 마지막 중복 유지
    assert np.isnan(out["close"].iloc[1])       # 0원 → 결측 (거래정지)
    assert "value" in out


def test_split_adjustment_removes_fake_return():
    # 3일차에 1:2 액면분할: 종가 100 → 50, 실제 수익률 0%
    df = pd.DataFrame({
        "date": pd.bdate_range("2024-01-01", periods=4),
        "ticker": "000010",
        "open": [98, 100, 50, 51], "high": [100, 100, 50, 52], "low": [97, 99, 49, 50],
        "close": [99, 100, 50, 51], "volume": [10, 10, 20, 20],
        "change": [np.nan, 100 / 99 - 1, 0.0, 0.02],
    })
    out = adjust_with_reported_change(validate_panel(df))
    rets = out["close"].pct_change().dropna().to_numpy()
    assert rets == pytest.approx([100 / 99 - 1, 0.0, 0.02], abs=1e-9)
    assert out["close"].iloc[-1] == 51           # 최신 가격은 실제 가격
    assert out["open"].iloc[0] == pytest.approx(49)
    assert out["volume"].iloc[0] == pytest.approx(20)


def test_small_rounding_differences_are_not_treated_as_corporate_actions():
    df = pd.DataFrame({
        "date": pd.bdate_range("2024-01-01", periods=3), "ticker": "000020",
        "open": [100, 101, 102], "high": [100, 101, 102], "low": [100, 101, 102],
        "close": [100, 101.3, 102], "volume": [1, 1, 1],
        "change": [np.nan, 0.01, 0.0069],          # 반올림된 등락률
    })
    out = adjust_with_reported_change(validate_panel(df))
    assert out["close"].tolist() == [100, 101.3, 102]


def test_load_csv_dir_legacy_format(tmp_path):
    hdr = "Date,Open,High,Low,Close,Volume,MA5,RSI\n"
    (tmp_path / "stock_005930_20260519.csv").write_text(hdr + "2025-05-20,1,1,1,1,1,0,0\n", encoding="utf-8")
    (tmp_path / "stock_005930_20260520.csv").write_text(
        hdr + "2025-05-20,56200,56700,55700,55900,9080577,0.0,0.0\n"
              "2025-05-21,56200,56600,55700,55700,7794181,0.0,0.0\n", encoding="utf-8-sig")
    (tmp_path / "stock_^KS11_20260520.csv").write_text(hdr + "2025-05-20,1,1,1,1,1,0,0\n")
    panel = load_csv_dir(tmp_path)
    assert panel["ticker"].unique().tolist() == ["005930"]
    assert panel["close"].tolist() == [55900, 55700]   # 최신 파일 사용
    assert "MA5" not in panel.columns                   # 오염된 파생지표는 버림


@pytest.mark.skipif(not (REPO / "legacy/backend/data").exists(), reason="legacy 데이터 없음")
def test_load_real_legacy_cache():
    panel = load_csv_dir(REPO / "legacy/backend/data")
    assert panel["ticker"].str.fullmatch(r"\d{6}").all()
    assert panel["close"].gt(0).all()
