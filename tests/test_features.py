import numpy as np
import pandas as pd
import pytest

from quant.features import (ALL_FEATURES, build_dataset, compute_wide_features, cross_sectional_rank,
                            forward_returns, wilder_rsi)

from .conftest import tiny_panel


def test_wilder_rsi_reference_values():
    # 모두 상승 → 100, 모두 하락 → 0
    up = pd.DataFrame({"a": np.arange(1, 40, dtype=float)})
    down = pd.DataFrame({"a": np.arange(40, 1, -1, dtype=float)})
    assert wilder_rsi(up).iloc[-1, 0] == pytest.approx(100)
    assert wilder_rsi(down).iloc[-1, 0] == pytest.approx(0)
    # 손계산: 첫 period 구간은 결측
    assert wilder_rsi(up).iloc[:14, 0].isna().all()


def test_wilder_rsi_matches_manual_recursion():
    rng = np.random.default_rng(0)
    c = pd.Series(100 + rng.normal(0, 1, 60).cumsum())
    d = c.diff().to_numpy()
    a = 1 / 14
    ag = al = None
    manual = []
    for x in d[1:]:
        g, l = max(x, 0.0), max(-x, 0.0)
        ag = g if ag is None else (1 - a) * ag + a * g     # Wilder 평활
        al = l if al is None else (1 - a) * al + a * l
        manual.append(100 - 100 / (1 + ag / al))
    got = wilder_rsi(c.to_frame("x"))["x"].to_numpy()[1:]
    assert np.allclose(got[13:], manual[13:])
    assert np.isnan(got[:13]).all()


def test_features_do_not_look_ahead(small_panel):
    """T 이후 가격을 망가뜨려도 T 까지의 피처는 변하지 않아야 한다."""
    T = small_panel["date"].sort_values().unique()[600]
    base = compute_wide_features(small_panel)
    corrupted = small_panel.copy()
    future = corrupted["date"] > T
    for c in ("open", "high", "low", "close"):
        corrupted.loc[future, c] *= np.random.default_rng(1).uniform(0.5, 2.0, future.sum())
    corrupted.loc[future, "volume"] *= 7
    corrupted["value"] = corrupted["close"] * corrupted["volume"]
    after = compute_wide_features(corrupted)
    assert set(base) >= {n for n in ALL_FEATURES if not n.startswith(("foreign", "inst", "buyback", "dilution",
                                                                     "contract", "risk", "disc"))}
    for name in base:
        pd.testing.assert_frame_equal(base[name].loc[:T], after[name].loc[:T], check_exact=False,
                                      obj=name)


def test_forward_return_uses_next_open_to_open():
    closes = [10, 11, 12, 13, 14, 15, 16, 17]
    opens = [9.5, 10.5, 11.5, 12.5, 13.5, 14.5, 15.5, 16.5]
    p = tiny_panel({"000010": closes}, opens={"000010": opens})
    fwd = forward_returns(p, horizon=2)["000010"]
    # T=0: open[1]=10.5 매수 → open[3]=12.5 매도
    assert fwd.iloc[0] == pytest.approx(12.5 / 10.5 - 1)
    # 마지막 1+h 일은 아직 모름
    assert fwd.iloc[-3:].isna().all()


def test_forward_return_on_delisting_uses_last_price():
    # 000020 은 5일차까지만 존재 (상장폐지). 다른 종목이 패널 길이를 유지
    p = tiny_panel({"000010": [10] * 10, "000020": [10, 10, 10, 8, 6, None, None, None, None, None]})
    fwd = forward_returns(p, horizon=3)["000020"]
    # T=2: open[3]=8 매수, 청산일 open[6] 없음 → 마지막 종가 6
    assert fwd.iloc[2] == pytest.approx(6 / 8 - 1)
    fwd_pen = forward_returns(p, horizon=3, delist_return=-1.0)["000020"]
    assert fwd_pen.iloc[2] == -1.0


def test_cross_sectional_rank_centered_and_keeps_nan():
    w = pd.DataFrame({"a": [1.0, 5.0], "b": [2.0, np.nan], "c": [3.0, 1.0]})
    r = cross_sectional_rank(w)
    assert r.iloc[0].sum() == pytest.approx(0)
    assert np.isnan(r.iloc[1]["b"])
    assert r.iloc[1].sum() == pytest.approx(0)


def test_market_wide_inputs_are_not_used_as_cross_sectional_features():
    """기존 버그 재발 방지: 모든 종목에 같은 값인 피처는 순위화하면 정보가 0이 된다."""
    assert not any(n.startswith(("sp500", "nasdaq", "usdkrw", "news")) for n in ALL_FEATURES)


def test_build_dataset_rejects_unknown_feature(small_panel):
    with pytest.raises(KeyError):
        build_dataset(small_panel, ["mom_12_1", "magic"], 5)
