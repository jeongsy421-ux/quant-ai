import json

import numpy as np
import pandas as pd
import pytest

from quant.config import load_config
from quant.data import validate_panel
from quant.data.synthetic import make_market
from quant.live import latest_signal
from quant.pipeline import backtest, prepare
from quant.portfolio import run_backtest, select_with_buffer
from quant.research import holdout_uses, record_trial, research_window, trial_stats, strategy_id
from quant.universe import eligibility, rebalance_dates
from quant.walkforward import training_cutoff, walk_forward_scores

from .conftest import tiny_panel


# ── 설정 ──────────────────────────────────────────────────────────────
def test_unknown_config_key_rejected():
    with pytest.raises(KeyError):
        load_config(None, {"backtest": {"topn": 3}})


def test_bad_cost_rejected():
    with pytest.raises(ValueError):
        load_config(None, {"costs": {"sell_tax": 0.2}})   # 20% — 단위 실수


# ── 유니버스 ──────────────────────────────────────────────────────────
def test_eligibility_handles_new_listing_and_preferred(cfg):
    p = tiny_panel({"000010": [2000] * 40, "000020": [None] * 10 + [2000] * 30, "000015": [2000] * 40})
    c = load_config(None, {"universe": {"min_history": 20, "min_avg_value": 0}}).universe
    el = eligibility(p, c)
    assert el["000010"].iloc[19] and not el["000010"].iloc[18]
    assert not el["000020"].iloc[28] and el["000020"].iloc[29]     # 상장 후 20일째부터
    assert not el["000015"].any()                                   # 우선주(끝자리≠0) 제외


def test_rebalance_dates_non_overlapping():
    days = pd.bdate_range("2020-01-01", periods=30)
    r = rebalance_dates(days, "2020-01-03", None, 5)
    assert (np.diff(days.get_indexer(r)) == 5).all()


# ── 워크포워드 누수 방지 ──────────────────────────────────────────────
def test_training_never_sees_unrealized_labels(small_panel, cfg, monkeypatch):
    c = load_config(None, {**{k: v for k, v in cfg.to_dict().items() if k in ("universe", "research")},
                           "model": {"kind": "ridge", "retrain_every": 1, "train_years": 1.0},
                           "backtest": {"start": "2016-03-01", "horizon": 5}})
    prep = prepare(small_panel, c)
    rebal = rebalance_dates(prep.trading_days, "2016-06-01", "2017-06-01", 5)
    seen = []

    from quant import models
    orig_fit = models.RidgeModel.fit

    def spy(self, X, y):
        seen.append(X.index.get_level_values("date").max())
        return orig_fit(self, X, y)

    monkeypatch.setattr(models.RidgeModel, "fit", spy)
    walk_forward_scores(prep.dataset, prep.elig_long, rebal, prep.trading_days, c)
    assert seen, "학습이 한 번도 일어나지 않음"
    days = prep.trading_days
    for d, last_train in zip([d for d in rebal if training_cutoff(days, d, 5, c.model.embargo_days)], seen):
        # 마지막 학습 샘플의 라벨 청산일(open[t+1+h])이 D 이전이어야 한다
        exit_pos = days.get_loc(last_train) + 1 + 5
        assert exit_pos <= days.get_loc(d) - c.model.embargo_days


# ── 포트폴리오 ────────────────────────────────────────────────────────
def test_select_with_buffer_keeps_near_top_holdings():
    ranked = list("abcdefghij")
    assert select_with_buffer(ranked, {"e"}, top_n=3, buffer=2.0) == ["e", "a", "b"]
    assert select_with_buffer(ranked, {"j"}, top_n=3, buffer=2.0) == ["a", "b", "c"]


def test_costs_only_on_turnover(cfg):
    dates = pd.bdate_range("2020-01-01", periods=4)
    tick = ["000010", "000020", "000030"]
    scores = pd.DataFrame([(d, t, s) for d in dates for t, s in zip(tick, [3, 2, 1])],
                          columns=["date", "ticker", "score"])
    fwd = pd.DataFrame(0.0, index=dates, columns=tick)
    fwd.index.name, fwd.columns.name = "date", "ticker"
    elig = pd.DataFrame(True, index=dates, columns=tick)
    c = load_config(None, {"backtest": {"top_n": 2, "buffer": 1.0}})
    res = run_backtest(scores, fwd, elig, c).periods
    buy = c.costs.commission + c.costs.slippage
    assert res["cost"].iloc[0] == pytest.approx(buy)          # 최초 100% 매수
    assert (res["cost"].iloc[1:] == 0).all()                  # 같은 종목 유지 → 비용 0
    assert res["n_holdings"].eq(2).all()


def test_untradeable_pick_stays_cash():
    dates = pd.bdate_range("2020-01-01", periods=2)
    scores = pd.DataFrame({"date": [dates[0]] * 2, "ticker": ["000010", "000020"], "score": [2, 1]})
    fwd = pd.DataFrame({"000010": [np.nan, 0], "000020": [0.10, 0]}, index=dates)
    fwd.index.name, fwd.columns.name = "date", "ticker"
    elig = pd.DataFrame(True, index=dates, columns=fwd.columns)
    c = load_config(None, {"backtest": {"top_n": 1}})
    res = run_backtest(scores, fwd, elig, c).periods
    # 1등이 거래정지 → 2등으로 대체하지 않고 현금 (미래 정보 사용 금지)
    assert res["gross"].iloc[0] == 0.0


# ── 홀드아웃 ──────────────────────────────────────────────────────────
def test_research_window_excludes_holdout(cfg):
    last = pd.Timestamp("2019-12-31")
    s, e = research_window(cfg, last, final=False)
    assert e < pd.Timestamp(cfg.research.holdout_start)
    s2, e2 = research_window(cfg, last, final=True)
    assert s2 == pd.Timestamp(cfg.research.holdout_start) and e2 == last


def test_backtest_never_uses_returns_after_holdout(small_panel, cfg):
    result, metrics, (start, end) = backtest(small_panel, cfg)
    days = pd.DatetimeIndex(sorted(small_panel["date"].unique()))
    last_signal = result.periods["date"].max()
    exit_day = days[days.get_loc(last_signal) + 1 + cfg.backtest.horizon]
    assert exit_day <= pd.Timestamp(cfg.research.holdout_start)


def test_trial_log_counts_distinct_strategies(tmp_path, cfg):
    log = tmp_path / "t.jsonl"
    m = {"ic": {"mean": 0.01, "t": 1.0}, "excess_ann": 0.0, "excess_sr_period": 0.1, "passed": False}
    record_trial(log, cfg, m, final=False)
    record_trial(log, cfg, m, final=False)          # 같은 설정 재실행
    assert trial_stats(log, strategy_id(cfg))[0] == 1
    cfg.backtest.top_n += 1
    assert trial_stats(log, strategy_id(cfg))[0] == 2
    record_trial(log, cfg, m, final=True)
    assert holdout_uses(log) == 1
    assert all("id" in json.loads(l) for l in log.read_text().splitlines())


# ── 통계적 건전성: 위양성 / 검출력 ─────────────────────────────────────
def _quick_cfg(tmp_path):
    return load_config(None, {
        "universe": {"min_avg_value": 0.0},
        "backtest": {"start": "2016-06-01"},
        "research": {"holdout_start": "2020-06-01", "trials_log": str(tmp_path / "t.jsonl"),
                     "n_permutations": 200, "n_bootstrap": 300},
    })


@pytest.mark.parametrize("seed", [21, 22])
def test_no_alpha_is_not_approved(tmp_path, seed):
    panel = validate_panel(make_market(n_tickers=100, n_days=1500, alpha=0.0, seed=seed))
    _, m, _ = backtest(panel, _quick_cfg(tmp_path))
    assert not m["passed"]
    assert abs(m["ic"]["t"]) < 3


def test_planted_alpha_is_detected(tmp_path):
    panel = validate_panel(make_market(n_tickers=100, n_days=1500, alpha=1.5, seed=3))
    _, m, _ = backtest(panel, _quick_cfg(tmp_path))
    assert m["ic"]["t"] > 2 and m["perm_p"] < 0.05


# ── 실전 신호 ─────────────────────────────────────────────────────────
def test_live_signal_respects_budget_and_integer_shares(small_panel, cfg):
    sig = latest_signal(small_panel, cfg, holdings=["999990"])
    assert len(sig["orders"]) == cfg.backtest.top_n
    budget = cfg.backtest.capital / cfg.backtest.top_n
    for o in sig["orders"]:
        assert isinstance(o["shares"], int) and o["amount"] <= budget + 1e-6
    assert sig["sell"] == ["999990"]
    assert sig["cash_left"] >= 0
