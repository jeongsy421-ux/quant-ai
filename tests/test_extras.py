"""수급·공시 데이터 테스트 (네트워크 없음: 가짜 응답 주입)."""
import numpy as np
import pandas as pd
import pytest

from quant.config import load_config
from quant.data import validate_panel
from quant.data.disclosures import classify, fetch_dart_disclosures, merge_disclosures
from quant.data.flows import fetch_krx_flows, merge_flows, parse_net_purchases
from quant.data.synthetic import make_market
from quant.features import build_dataset, compute_wide_features
from quant.live import latest_signal
from quant.pipeline import backtest

from .conftest import tiny_panel


# ── 공시 분류 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("name, expected", [
    ("주요사항보고서(자기주식취득결정)", "disc_buyback"),
    ("주요사항보고서(유상증자결정)", "disc_dilution"),
    ("주요사항보고서(전환사채권 발행결정)", "disc_dilution"),
    ("단일판매ㆍ공급계약체결", "disc_contract"),
    ("단일판매·공급계약체결(자율공시)", "disc_contract"),
    ("연결재무제표기준영업(잠정)실적(공정공시)", "disc_earnings"),
    ("불성실공시법인지정", "disc_risk"),
    ("무상증자결정", "disc_bonus"),
])
def test_classify_events(name, expected):
    assert expected in classify(name)
    assert "disc_any" in classify(name)


def test_corrections_are_not_new_events():
    assert classify("[기재정정]주요사항보고서(유상증자결정)") == []


def test_unrelated_disclosure_counts_only_as_any():
    assert classify("임원ㆍ주요주주특정증권등소유상황보고서") == ["disc_any"]


# ── 공시 결합 ─────────────────────────────────────────────────────────
def test_merge_disclosures_weekend_rollover_and_coverage():
    p = tiny_panel({"000010": [100] * 10, "000020": [100] * 10}, start="2024-01-01")   # 월~
    disc = pd.DataFrame({
        "date": pd.to_datetime(["2024-01-06", "2024-01-03"]),      # 토요일, 수요일
        "ticker": ["000010", "000020"],
        "report_nm": ["자기주식취득결정", "[기재정정]유상증자결정"],
        "rcept_no": ["1", "2"], "corp_cls": ["Y", "Y"],
    })
    out = merge_disclosures(p, disc, ("2024-01-02", "2024-01-10")).set_index(["date", "ticker"])
    # 토요일 공시 → 다음 거래일(1/8 월)
    assert out.loc[(pd.Timestamp("2024-01-08"), "000010"), "disc_buyback"] == 1
    # 정정공시는 사건 아님 → 0
    assert out.loc[(pd.Timestamp("2024-01-03"), "000020"), "disc_dilution"] == 0
    # 수집 기간 안 '공시 없음' = 0, 밖 = 결측
    assert out.loc[(pd.Timestamp("2024-01-04"), "000010"), "disc_buyback"] == 0
    assert np.isnan(out.loc[(pd.Timestamp("2024-01-01"), "000010"), "disc_buyback"])
    assert np.isnan(out.loc[(pd.Timestamp("2024-01-12"), "000010"), "disc_buyback"])


# ── DART 수집 (가짜 세션) ──────────────────────────────────────────────
class FakeResp:
    def __init__(self, js):
        self._js = js

    def raise_for_status(self):
        pass

    def json(self):
        return self._js


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append(params)
        if params["pblntf_ty"] == "I":
            return FakeResp({"status": "013", "message": "조회된 데이타가 없습니다."})
        item = lambda no, cls, code: {"rcept_dt": params["bgn_de"], "stock_code": code, "corp_cls": cls,
                                      "report_nm": "자기주식취득결정", "rcept_no": no}
        pages = {1: [item("a", "Y", "5930"), item("b", "E", "")], 2: [item("c", "K", "035720"), item("a", "Y", "5930")]}
        return FakeResp({"status": "000", "total_page": 2, "list": pages[params["page_no"]]})


def test_fetch_dart_paginates_filters_and_caches(tmp_path):
    s = FakeSession()
    out = fetch_dart_disclosures("2020-01-01", "2020-02-29", api_key="TEST", session=s, cache_dir=tmp_path, pause=0)
    assert sorted(out["rcept_no"]) == ["a", "a", "c", "c"]           # 월 2개 x (a,c), E(기타법인)·중복 제거
    assert set(out["ticker"]) == {"005930", "035720"}
    n_calls = len(s.calls)
    fetch_dart_disclosures("2020-01-01", "2020-02-29", api_key="TEST", session=s, cache_dir=tmp_path, pause=0)
    assert len(s.calls) == n_calls                                     # 지난 달은 캐시 사용


def test_fetch_dart_requires_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DART_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DART_API_KEY"):
        fetch_dart_disclosures("2020-01-01", "2020-01-31", cache_dir=tmp_path)


# ── KRX 수급 수집 (가짜 fetcher) ──────────────────────────────────────
def _krx_table(rows):
    return pd.DataFrame(rows, columns=["티커", "종목명", "순매수거래대금"]).set_index("티커")


def test_fetch_krx_flows_parses_skips_holidays_and_caches(tmp_path):
    calls = []

    def fetcher(d, d2, market, investor):
        calls.append((d, market, investor))
        if d == "20240102":
            return pd.DataFrame()                                       # 휴장/로그인 실패
        val = 100.0 if investor == "외국인" else -50.0
        return _krx_table([("005930" if market == "KOSPI" else "035720", "x", val)])

    dates = [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
    out = fetch_krx_flows(dates, cache_dir=tmp_path, pause=0, fetcher=fetcher)
    assert out["date"].nunique() == 1
    row = out.set_index("ticker").loc["005930"]
    assert row["foreign_net"] == 100 and row["inst_net"] == -50
    n = len(calls)
    fetch_krx_flows(dates, cache_dir=tmp_path, pause=0, fetcher=fetcher)
    assert len(calls) == n + 4                                          # 빈 날만 다시 요청


def test_fetch_krx_flows_requires_login(monkeypatch, tmp_path):
    monkeypatch.delenv("KRX_ID", raising=False)
    monkeypatch.delenv("KRX_PW", raising=False)
    with pytest.raises(RuntimeError, match="KRX_ID"):
        fetch_krx_flows([pd.Timestamp("2024-01-02")], cache_dir=tmp_path)


def test_parse_net_purchases_handles_empty():
    assert parse_net_purchases(pd.DataFrame()).empty


def test_merge_flows_zero_inside_coverage_nan_outside():
    p = tiny_panel({"000010": [100] * 4, "000020": [100] * 4})
    d = sorted(p["date"].unique())
    flows = pd.DataFrame({"date": [d[1]], "ticker": ["000010"], "foreign_net": [5.0], "inst_net": [1.0]})
    out = merge_flows(p, flows).set_index(["date", "ticker"])
    assert out.loc[(d[1], "000010"), "foreign_net"] == 5
    assert out.loc[(d[1], "000020"), "foreign_net"] == 0           # 받은 날, 목록에 없음 = 0
    assert np.isnan(out.loc[(d[0], "000010"), "foreign_net"])     # 받지 않은 날 = 결측


# ── 피처 ──────────────────────────────────────────────────────────────
def test_flow_features_need_full_window_and_no_lookahead():
    panel = validate_panel(make_market(10, 400, flow_alpha=1.0, seed=2))
    T = sorted(panel["date"].unique())[300]
    base = compute_wide_features(panel)["foreign_flow_20"]
    hole = panel.copy()
    hole.loc[hole["date"] == sorted(panel["date"].unique())[290], "foreign_net"] = np.nan
    f = compute_wide_features(hole)["foreign_flow_20"]
    assert f.loc[T].isna().all()                                       # 창 안에 결측일 → 결측
    fut = panel.copy()
    fut.loc[fut["date"] > T, "foreign_net"] *= -3
    pd.testing.assert_frame_equal(base.loc[:T], compute_wide_features(fut)["foreign_flow_20"].loc[:T])


def test_missing_source_gives_actionable_error(small_panel):
    with pytest.raises(KeyError, match="fetch-flows"):
        build_dataset(small_panel, ["foreign_flow_20"], 5)


# ── 파이프라인: 기존 실패 재현 방지 + 검출력 ───────────────────────────
def _flow_cfg(tmp_path, **bt):
    return load_config(None, {
        "universe": {"min_avg_value": 0.0},
        "model": {"weights": {"foreign_flow_20": 1.0}},
        "backtest": {"start": "2016-06-01", **bt},
        "research": {"holdout_start": "2020-06-01", "trials_log": str(tmp_path / "t.jsonl"),
                     "n_permutations": 200, "n_bootstrap": 300},
    })


def test_recent_only_flows_are_rejected(tmp_path):
    """legacy 의 KIS 수급처럼 최근 구간에만 데이터가 있으면 실행을 거부해야 한다."""
    panel = validate_panel(make_market(80, 1500, flow_alpha=1.0, seed=5))
    cut = sorted(panel["date"].unique())[-300]
    panel.loc[panel["date"] < cut, ["foreign_net", "inst_net"]] = np.nan
    with pytest.raises(ValueError, match="피처 데이터가 부족"):
        backtest(panel, _flow_cfg(tmp_path))


def test_flow_signal_detected_and_noise_rejected(tmp_path):
    real = validate_panel(make_market(100, 1500, flow_alpha=1.0, seed=8))
    _, m, _ = backtest(real, _flow_cfg(tmp_path))
    assert m["ic"]["t"] > 2 and m["perm_p"] < 0.05
    noise = validate_panel(make_market(100, 1500, flow_alpha=0.0, seed=8))
    _, m0, _ = backtest(noise, _flow_cfg(tmp_path))
    assert not m0["passed"] and abs(m0["ic"]["t"]) < 3


def test_live_signal_refuses_stale_flows(tmp_path):
    panel = validate_panel(make_market(60, 900, flow_alpha=1.0, seed=4))
    last = panel["date"].max()
    panel.loc[panel["date"] == last, ["foreign_net", "inst_net"]] = np.nan   # 오늘 수급 미수집
    with pytest.raises(RuntimeError, match="피처 데이터가 비어"):
        latest_signal(panel, _flow_cfg(tmp_path))
