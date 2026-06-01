#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
indicators.py — 기술적 지표 계산 + AI 확률 추정기
(xrp_scalper_v300 FeatureProcessor / OpenVINOEngine 의 GUI 포팅 버전)
"""
import numpy as np
import pandas as pd

try:
    import openvino as ov
    OPENVINO_AVAILABLE = True
except ImportError:
    OPENVINO_AVAILABLE = False


class FeatureProcessor:
    FEATURE_COLUMNS = [
        "close", "high", "low", "volume", "sma", "std",
        "bb_upper", "bb_lower", "mfi", "rsi", "macd",
        "macd_signal", "stoch_k", "stoch_d", "atr",
    ]

    def add_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        df["sma"] = df["close"].rolling(20).mean()
        df["std"] = df["close"].rolling(20).std()
        df["bb_upper"] = df["sma"] + 2 * df["std"]
        df["bb_lower"] = df["sma"] - 2 * df["std"]

        tp = (df["high"] + df["low"] + df["close"]) / 3
        mf = tp * df["volume"]
        pos_mf = mf.where(tp > tp.shift(1), 0).rolling(14).sum()
        neg_mf = mf.where(tp < tp.shift(1), 0).rolling(14).sum()
        df["mfi"] = 100 - (100 / (1 + pos_mf / (neg_mf + 1e-9)))

        delta = df["close"].diff()
        gain = delta.where(delta > 0, 0).rolling(14).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
        df["rsi"] = 100 - (100 / (1 + gain / (loss + 1e-9)))

        exp12 = df["close"].ewm(span=12, adjust=False).mean()
        exp26 = df["close"].ewm(span=26, adjust=False).mean()
        df["macd"] = exp12 - exp26
        df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()

        low14 = df["low"].rolling(14).min()
        high14 = df["high"].rolling(14).max()
        df["stoch_k"] = 100 * (df["close"] - low14) / ((high14 - low14) + 1e-9)
        df["stoch_d"] = df["stoch_k"].rolling(3).mean()

        tr1 = df["high"] - df["low"]
        tr2 = (df["high"] - df["close"].shift()).abs()
        tr3 = (df["low"] - df["close"].shift()).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        df["atr"] = tr.ewm(span=14, adjust=False).mean()

        df["volume_sma"] = df["volume"].rolling(20).mean()
        bb_range = df["bb_upper"] - df["bb_lower"]
        df["bb_position"] = (df["close"] - df["bb_lower"]) / (bb_range + 1e-9)
        df["sma_slope"] = (df["sma"] - df["sma"].shift(5)) / (df["sma"].shift(5) + 1e-9)
        df["macd_hist"] = df["macd"] - df["macd_signal"]
        df["macd_hist_slope"] = df["macd_hist"] - df["macd_hist"].shift(3)
        return df

    def prepare_input(self, df: pd.DataFrame, window: int = 60):
        try:
            from sklearn.preprocessing import RobustScaler
        except ImportError:
            return None
        subset = df[self.FEATURE_COLUMNS].tail(window)
        if len(subset) < window or subset.isnull().values.any():
            return None
        scaled = RobustScaler().fit_transform(subset)
        return scaled.reshape(1, window, len(self.FEATURE_COLUMNS)).astype(np.float32)


class AIEngine:
    """OpenVINO IR 모델이 있으면 추론, 없으면 지표 기반 수학적 시뮬레이션."""

    def __init__(self, model_xml="model.xml", use_openvino=False, logger=None):
        self.log = logger or (lambda *a, **k: None)
        self.fallback = True
        if use_openvino and OPENVINO_AVAILABLE:
            try:
                from pathlib import Path
                if Path(model_xml).exists():
                    core = ov.Core()
                    self.compiled = core.compile_model(core.read_model(model_xml), "CPU")
                    self.out = self.compiled.output(0)
                    self.fallback = False
                    self.log(f"✅ OpenVINO 모델 로드: {model_xml}")
            except Exception as e:
                self.log(f"⚠️ OpenVINO 로드 실패, 시뮬레이터 사용: {e}")

    def predict(self, input_data, latest_row=None) -> float:
        if not self.fallback and input_data is not None:
            try:
                res = self.compiled([input_data])[self.out]
                return float(np.clip(res[0][0], 0.0, 1.0))
            except Exception as e:
                self.log(f"⚠️ 추론 오류, 시뮬레이션 대체: {e}")
        return self._simulate(latest_row)

    @staticmethod
    def _simulate(row) -> float:
        if row is None:
            return 0.5
        try:
            rsi = row.get("rsi", 50)
            macd_hist = row.get("macd_hist", 0)
            slope = row.get("sma_slope", 0)
            bias = 0.50
            if rsi < 30:
                bias += 0.15
            elif rsi > 70:
                bias -= 0.15
            if macd_hist > 0:
                bias += 0.05
            if slope > 0:
                bias += 0.05
            return float(np.clip(bias + np.random.uniform(-0.02, 0.02), 0.0, 1.0))
        except Exception:
            return 0.5
