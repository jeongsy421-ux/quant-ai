import pandas as pd
import pytest

from quant.config import load_config
from quant.data import validate_panel
from quant.data.synthetic import make_market


@pytest.fixture(scope="session")
def small_panel() -> pd.DataFrame:
    return validate_panel(make_market(n_tickers=60, n_days=900, alpha=1.0, seed=11))


@pytest.fixture
def cfg(tmp_path):
    return load_config(None, {
        "universe": {"min_avg_value": 0.0, "min_history": 260},
        "backtest": {"start": "2016-03-01", "top_n": 8},
        "research": {"holdout_start": "2018-01-01", "trials_log": str(tmp_path / "trials.jsonl"),
                     "n_permutations": 100, "n_bootstrap": 200},
    })


def tiny_panel(prices: dict[str, list[float]], start="2020-01-01", opens: dict[str, list[float]] | None = None):
    dates = pd.bdate_range(start, periods=max(len(v) for v in prices.values()))
    rows = []
    for t, closes in prices.items():
        op = (opens or {}).get(t, closes)
        for i, c in enumerate(closes):
            if c is None:
                continue
            rows.append({"date": dates[i], "ticker": t, "open": op[i], "high": max(op[i], c),
                         "low": min(op[i], c), "close": c, "volume": 1000})
    return validate_panel(pd.DataFrame(rows))
