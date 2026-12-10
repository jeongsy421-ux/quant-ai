"""설정 (단일 진실 공급원).

기존 코드의 문제: SECTOR_MAP·FEATURES·COST 등이 6개 이상 스크립트에 복붙되어 있었고,
검증 스크립트가 import 하던 `RANKING_UNIVERSE`는 config.py에 존재하지 않아 실행조차 불가했다.
모든 파라미터는 여기 한 곳에서 정의하고, TOML 파일로 덮어쓴다.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass, asdict
from pathlib import Path
from typing import Any


@dataclass
class DataConfig:
    panel_path: str = "cache/panel.parquet"   # 정규화된 long-format 패널
    benchmark_path: str = ""                  # 선택: 지수 CSV(date, close) — 비어 있으면 유니버스 동일가중
    flows_path: str = ""                      # 선택: 수급 parquet (fetch-flows 생성)
    disclosures_path: str = ""                # 선택: 공시 parquet (fetch-dart 생성)


@dataclass
class UniverseConfig:
    min_price: float = 1_000.0             # 동전주 제외 (원)
    min_avg_value: float = 1_000_000_000.0  # 20일 평균 거래대금 하한 (원) — 실제 체결 가능성
    min_history: int = 260                 # 피처 계산에 필요한 최소 상장 거래일
    common_only: bool = True               # 보통주만 (종목코드 끝자리 0). 우선주 제외
    exclude: list[str] = field(default_factory=list)


@dataclass
class ModelConfig:
    # composite: 학습 없는 고정 팩터 합성(기준선). ridge / lgbm: 워크포워드 학습 모델
    kind: str = "composite"
    # composite 가중치: 부호는 사전에 정한 경제적 가설 방향. 데이터로 튜닝하지 않는다.
    weights: dict[str, float] = field(default_factory=lambda: {
        "mom_12_1": 1.0,
        "rev_5": 0.5,
        "vol_60": -0.5,
        "dist_high_252": 0.5,
    })
    # 학습 모델(ridge/lgbm)이 쓸 피처. 비우면 weights 의 키와 동일 (기준선과 공정 비교)
    features: list[str] = field(default_factory=list)
    train_years: float = 3.0       # 롤링 학습 창
    retrain_every: int = 4         # 리밸런싱 N회마다 재학습 (5일 보유면 약 월 1회)
    embargo_days: int = 5          # 라벨 구간 겹침 이후 추가 금지 구간
    ridge_alpha: float = 10.0
    seed: int = 42


@dataclass
class BacktestConfig:
    horizon: int = 5           # 보유 기간(거래일). 신호 T 종가 → T+1 시가 매수 → T+1+h 시가 매도
    top_n: int = 10            # 보유 종목 수
    buffer: float = 1.5        # 보유 종목은 순위 top_n*buffer 안이면 유지 (회전율 억제)
    start: str = "2016-01-01"
    end: str = ""              # 비우면 데이터 끝까지 (단, holdout 규칙 적용)
    capital: float = 2_000_000.0
    delist_return: float | None = None   # 청산일 가격이 없을 때(상폐 등) 수익률 가정. None=마지막 가격 사용


@dataclass
class CostConfig:
    commission: float = 0.00015   # 위탁수수료 편도 0.015%
    sell_tax: float = 0.0020      # 증권거래세(매도 시) 0.20% — 연도별 세율은 직접 확인 후 조정
    slippage: float = 0.0010      # 편도 슬리피지 0.10%


@dataclass
class RegimeConfig:
    enabled: bool = False
    ma_days: int = 200        # 유니버스 동일가중 지수가 MA 아래면 노출 축소
    exposure_off: float = 0.0  # 약세장 투자 비중 (0 = 전액 현금)


@dataclass
class ResearchConfig:
    # 홀드아웃(락박스): 이 날짜 이후 데이터는 --final 없이 절대 보지 않는다.
    # 기존 실패 원인: 2024-25 구간을 반복해서 보며 튜닝 → 우연히 좋아진 결과(p=0.00)만 남음.
    holdout_start: str = "2025-07-01"
    trials_log: str = "runs/trials.jsonl"
    # 연구 구간의 어느 해라도 피처가 이 비율보다 적게 존재하면 실행 거부.
    # (기존 실패: 수급이 최근 30일에만 있고 과거는 0 → 사실상 '최근 여부' 피처가 됨)
    min_feature_coverage: float = 0.5
    n_permutations: int = 1000
    n_bootstrap: int = 2000
    seed: int = 7


@dataclass
class Config:
    data: DataConfig = field(default_factory=DataConfig)
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    backtest: BacktestConfig = field(default_factory=BacktestConfig)
    costs: CostConfig = field(default_factory=CostConfig)
    regime: RegimeConfig = field(default_factory=RegimeConfig)
    research: ResearchConfig = field(default_factory=ResearchConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _merge(obj: Any, overrides: dict[str, Any], path: str = "") -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in overrides.items():
        if key not in known:
            raise KeyError(f"알 수 없는 설정 키: {path}{key}")
        current = getattr(obj, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise TypeError(f"{path}{key} 는 테이블이어야 합니다")
            _merge(current, value, f"{path}{key}.")
        else:
            setattr(obj, key, value)


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    if path:
        with open(path, "rb") as fh:
            _merge(cfg, tomllib.load(fh))
    if overrides:
        _merge(cfg, overrides)
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    if cfg.backtest.horizon < 1:
        raise ValueError("horizon 은 1 이상이어야 합니다")
    if cfg.backtest.top_n < 1:
        raise ValueError("top_n 은 1 이상이어야 합니다")
    if cfg.backtest.buffer < 1.0:
        raise ValueError("buffer 는 1.0 이상이어야 합니다")
    if cfg.model.kind not in {"composite", "ridge", "lgbm"}:
        raise ValueError(f"지원하지 않는 모델: {cfg.model.kind}")
    for name in ("commission", "sell_tax", "slippage"):
        if not 0 <= getattr(cfg.costs, name) < 0.05:
            raise ValueError(f"costs.{name} 값이 비현실적입니다")
