"""점수 모델.

- CompositeModel : 학습 없음. 사전에 정한 방향·가중치로 순위 피처를 더한다. → 과최적화 불가능한 기준선.
- RidgeModel     : 순위 피처 → 다음 기간 수익률 순위 선형회귀.
- LGBMModel      : 얕은 GBM. 기준선을 이기지 못하면 쓰지 않는다.

기존 문제: XGB(150 trees)를 리밸런싱마다 재학습, 분류 정확도(shuffle 분할)로 성능을 평가.
여기서는 모든 모델을 같은 워크포워드·같은 지표(IC, 비용 후 초과수익)로 비교한다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import ModelConfig


class CompositeModel:
    needs_training = False

    def __init__(self, weights: dict[str, float]):
        if not weights:
            raise ValueError("composite 가중치가 비어 있습니다")
        self.weights = weights

    @property
    def features(self) -> list[str]:
        return list(self.weights)

    def fit(self, X: pd.DataFrame, y: pd.Series) -> "CompositeModel":
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        w = pd.Series(self.weights)
        Z = X[w.index].fillna(0.0)  # 결측 = 중앙값(순위 0)
        return Z.to_numpy() @ w.to_numpy()


class RidgeModel:
    needs_training = True

    def __init__(self, features: list[str], alpha: float = 10.0):
        from sklearn.linear_model import Ridge
        self.features = features
        self.model = Ridge(alpha=alpha)

    def fit(self, X: pd.DataFrame, y: pd.Series) -> "RidgeModel":
        self.model.fit(X[self.features].fillna(0.0), y)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return self.model.predict(X[self.features].fillna(0.0))

    def coefficients(self) -> pd.Series:
        return pd.Series(self.model.coef_, index=self.features)


class LGBMModel:
    needs_training = True

    def __init__(self, features: list[str], seed: int = 42):
        try:
            from lightgbm import LGBMRegressor
        except ImportError as e:  # pragma: no cover
            raise ImportError("pip install lightgbm 가 필요합니다") from e
        self.features = features
        self.model = LGBMRegressor(
            n_estimators=200, learning_rate=0.03, num_leaves=15, min_child_samples=200,
            subsample=0.7, subsample_freq=1, colsample_bytree=0.7, reg_lambda=5.0,
            random_state=seed, verbose=-1,
        )

    def fit(self, X: pd.DataFrame, y: pd.Series) -> "LGBMModel":
        self.model.fit(X[self.features], y)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return self.model.predict(X[self.features])


def make_model(cfg: ModelConfig, features: list[str]):
    if cfg.kind == "composite":
        return CompositeModel(cfg.weights)
    if cfg.kind == "ridge":
        return RidgeModel(features, cfg.ridge_alpha)
    if cfg.kind == "lgbm":
        return LGBMModel(features, cfg.seed)
    raise ValueError(cfg.kind)


def model_features(cfg: ModelConfig) -> list[str]:
    """composite 는 가중치의 키, 학습 모델은 같은 피처 집합을 쓴다 (비교 공정성)."""
    if cfg.kind != "composite" and cfg.features:
        return list(cfg.features)
    return list(cfg.weights)
