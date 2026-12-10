"""연구 규율: 홀드아웃(락박스)과 시도 기록.

기존 실패의 핵심: 같은 2024-25 데이터를 보며 피처·비용·종목 수를 계속 바꿔 돌렸고
(multi_period_validation.log 에 같은 날 3번 재실행, 결과가 -12% → +8% 로 바뀜)
좋게 나온 마지막 버전만 남았다. 이런 '데이터 스누핑'은 백테스트를 무의미하게 만든다.

- 모든 백테스트 실행은 trials.jsonl 에 기록된다 → DSR 계산 시 시도 횟수로 사용.
- holdout_start 이후 데이터는 `--final` 플래그 없이는 백테스트에 들어가지 않는다.
- 같은 홀드아웃을 두 번 이상 열면 경고한다 (두 번째부터는 더 이상 '본 적 없는' 데이터가 아님).
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .config import Config

log = logging.getLogger(__name__)


def research_window(cfg: Config, last_date: pd.Timestamp, final: bool) -> tuple[pd.Timestamp, pd.Timestamp]:
    start = pd.Timestamp(cfg.backtest.start)
    end = pd.Timestamp(cfg.backtest.end) if cfg.backtest.end else pd.Timestamp(last_date)
    holdout = pd.Timestamp(cfg.research.holdout_start)
    if final:
        return holdout, end
    return start, min(end, holdout - pd.Timedelta(days=1))


def strategy_id(cfg: Config) -> str:
    d = cfg.to_dict()
    key = {k: d[k] for k in ("universe", "model", "backtest", "costs", "regime")}
    return hashlib.sha1(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:10]


def load_trials(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def trial_stats(path: str | Path, current_id: str) -> tuple[int, float | None]:
    """(현재 포함 서로 다른 전략 시도 수, 과거 시도들의 기간 SR 분산). 같은 설정 재실행은 한 번으로 센다."""
    by_id: dict[str, float | None] = {}
    for t in load_trials(path):
        if not t.get("final"):
            by_id[t["id"]] = t.get("excess_sr_period")
    srs = [v for v in by_id.values() if v is not None and np.isfinite(v)]
    n = len(set(by_id) | {current_id})
    var = float(np.var(srs, ddof=1)) if len(srs) >= 2 else None
    return n, var


def record_trial(path: str | Path, cfg: Config, metrics: dict, final: bool, note: str = "") -> dict:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "id": strategy_id(cfg),
        "final": final,
        "model": cfg.model.kind,
        "features": list(cfg.model.features or cfg.model.weights),
        "top_n": cfg.backtest.top_n,
        "horizon": cfg.backtest.horizon,
        "ic_mean": _f(metrics["ic"]["mean"]),
        "ic_t": _f(metrics["ic"]["t"]),
        "excess_ann": _f(metrics["excess_ann"]),
        "excess_sr_period": _f(metrics["excess_sr_period"]),
        "passed": bool(metrics["passed"]),
        "note": note,
    }
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def holdout_uses(path: str | Path) -> int:
    return sum(1 for t in load_trials(path) if t.get("final"))


def _f(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if np.isfinite(x) else None
