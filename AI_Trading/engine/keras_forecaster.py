"""Keras-backed 5-minute metal forecaster.

This module loads the user's ``model.keras`` lazily and forecasts the latest
5-minute Gold/Silver candle without downloading long historical ranges.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean
from typing import Sequence


SUPPORTED_METALS = ("XAUUSD", "XAGUSD")
SOURCE_TIMEFRAME = "5m"
DEFAULT_MODEL_PATH = "model.keras"
LEGACY_MODEL_PATH = "mode.keras"


@dataclass(frozen=True)
class Candle:
    """Minimal OHLCV candle used for the Keras model input."""

    timestamp: float
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class TradeForecast:
    """Telegram-friendly forecast returned by the Keras model."""

    symbol: str
    timeframe: str
    action: str
    confidence: float
    entry: float
    stop_loss: float
    take_profit: float
    expected_move: float
    reason: str


METAL_SETTINGS = {
    "XAUUSD": {
        "name": "Gold",
        "min_tick": 0.01,
        "fallback_price": 2350.0,
        "risk_buffer": 2.0,
        "decimals": 2,
    },
    "XAGUSD": {
        "name": "Silver",
        "min_tick": 0.001,
        "fallback_price": 30.0,
        "risk_buffer": 0.05,
        "decimals": 3,
    },
}


def _round_price(symbol: str, price: float) -> float:
    return round(price, METAL_SETTINGS[symbol]["decimals"])


def _atr(candles: Sequence[Candle], period: int = 14) -> float:
    if len(candles) < 2:
        return METAL_SETTINGS["XAUUSD"]["min_tick"]

    ranges: list[float] = []
    for previous, current in zip(candles, candles[1:]):
        ranges.append(
            max(
                current.high - current.low,
                abs(current.high - previous.close),
                abs(current.low - previous.close),
            )
        )
    return fmean(ranges[-period:]) if ranges else 0.0


def _safe_float(value) -> float:
    if hasattr(value, "item"):
        return float(value.item())
    return float(value)


class KerasFiveMinuteForecaster:
    """Use ``model.keras`` to forecast the current 5-minute candle.

    The model is loaded on first use so the bot can still start compiling in
    environments where TensorFlow/Keras is not installed yet.  The input window
    is read from the model shape when possible; otherwise ``MODEL_WINDOW`` or 60
    candles is used.
    """

    def __init__(self, model_path: str | None = None, confidence_floor: float = 0.55):
        self.model_path = Path(model_path or os.getenv("KERAS_MODEL_PATH", self._default_model_path()))
        self.confidence_floor = float(os.getenv("MODEL_CONFIDENCE_FLOOR", confidence_floor))
        self.feature_mode = os.getenv("MODEL_FEATURE_MODE", "ohlcv").lower()
        self.normalize_input = os.getenv("MODEL_NORMALIZE_INPUT", "1") != "0"
        self._model = None

    def _default_model_path(self) -> str:
        if Path(DEFAULT_MODEL_PATH).exists():
            return DEFAULT_MODEL_PATH
        if Path(LEGACY_MODEL_PATH).exists():
            return LEGACY_MODEL_PATH
        return DEFAULT_MODEL_PATH

    def _load_model(self):
        if self._model is not None:
            return self._model
        if not self.model_path.exists():
            raise FileNotFoundError(
                f"Keras model not found at {self.model_path}. Set KERAS_MODEL_PATH or place model.keras/mode.keras in the repo."
            )

        try:
            from keras.models import load_model
        except ModuleNotFoundError:
            from tensorflow.keras.models import load_model

        self._model = load_model(self.model_path)
        return self._model

    def _input_shape(self) -> tuple | None:
        model = self._load_model()
        shape = getattr(model, "input_shape", None)
        if isinstance(shape, list):
            shape = shape[0]
        return tuple(shape) if shape else None

    def _window_size(self) -> int:
        configured = os.getenv("MODEL_WINDOW")
        if configured:
            return int(configured)

        shape = self._input_shape()
        if shape and len(shape) >= 3 and shape[1]:
            return int(shape[1])
        if shape and len(shape) == 2 and shape[1]:
            # A flat model often receives one close value per candle.
            return int(shape[1])
        return 60

    def _feature_count(self) -> int:
        shape = self._input_shape()
        if shape and len(shape) >= 3 and shape[-1]:
            return int(shape[-1])
        return 5 if self.feature_mode == "ohlcv" else 1

    def _pad_candles(self, candles: Sequence[Candle], window_size: int) -> list[Candle]:
        if not candles:
            raise ValueError("At least one 5-minute candle is required for prediction")
        window = list(candles[-window_size:])
        if len(window) < window_size:
            window = [window[0]] * (window_size - len(window)) + window
        return window

    def _features(self, candles: Sequence[Candle], feature_count: int) -> list[list[float]]:
        rows: list[list[float]] = []
        first_close = candles[0].close or 1.0
        max_volume = max((c.volume for c in candles), default=1.0) or 1.0

        for candle in candles:
            if self.normalize_input:
                close_base = first_close or 1.0
                row = [
                    (candle.open - close_base) / close_base,
                    (candle.high - close_base) / close_base,
                    (candle.low - close_base) / close_base,
                    (candle.close - close_base) / close_base,
                    candle.volume / max_volume,
                ]
            else:
                row = [candle.open, candle.high, candle.low, candle.close, candle.volume]
            rows.append(row[:feature_count] if feature_count <= 5 else row + [0.0] * (feature_count - 5))
        return rows

    def _model_input(self, candles: Sequence[Candle]):
        window_size = self._window_size()
        feature_count = self._feature_count()
        window = self._pad_candles(candles, window_size)
        features = self._features(window, feature_count)
        shape = self._input_shape()

        if shape and len(shape) == 2:
            data = [[row[-1] if feature_count == 1 else value for row in features for value in row]]
        else:
            data = [features]

        try:
            import numpy as np

            return np.array(data, dtype="float32")
        except ModuleNotFoundError:
            return data

    def _flatten_prediction(self, prediction) -> list[float]:
        if hasattr(prediction, "reshape"):
            return [_safe_float(value) for value in prediction.reshape(-1)]
        if isinstance(prediction, (list, tuple)):
            values: list[float] = []
            for item in prediction:
                if isinstance(item, (list, tuple)) or hasattr(item, "reshape"):
                    values.extend(self._flatten_prediction(item))
                else:
                    values.append(_safe_float(item))
            return values
        return [_safe_float(prediction)]

    def _input_data_shape(self, data) -> tuple[int, ...]:
        if hasattr(data, "shape"):
            return tuple(int(part) for part in data.shape)
        if isinstance(data, list) and data:
            return (len(data),) + self._input_data_shape(data[0])
        return ()

    def _decode_prediction(self, prediction) -> tuple[str, float]:
        values = self._flatten_prediction(prediction)
        if len(values) >= 3:
            labels = ["SELL", "HOLD", "BUY"]
            index = max(range(3), key=lambda idx: values[idx])
            return labels[index], _safe_float(values[index]) * 100.0
        if len(values) == 2:
            index = max(range(2), key=lambda idx: values[idx])
            return ("SELL" if index == 0 else "BUY"), _safe_float(values[index]) * 100.0

        score = _safe_float(values[0])
        if score >= self.confidence_floor:
            return "BUY", score * 100.0
        if score <= (1.0 - self.confidence_floor):
            return "SELL", (1.0 - score) * 100.0
        return "HOLD", max(score, 1.0 - score) * 100.0

    def forecast(self, symbol: str, candles: Sequence[Candle]) -> TradeForecast:
        symbol = symbol.upper()
        if symbol not in SUPPORTED_METALS:
            raise ValueError(f"Unsupported metal symbol: {symbol}")

        model_input = self._model_input(candles)
        raw_prediction = self._load_model().predict(model_input, verbose=0)
        action, confidence = self._decode_prediction(raw_prediction)

        entry = candles[-1].close
        atr = max(_atr(candles), METAL_SETTINGS[symbol]["min_tick"])
        risk_distance = max(atr * 1.4, METAL_SETTINGS[symbol]["risk_buffer"])
        reward_distance = risk_distance * 2.0
        expected_move = max(atr, METAL_SETTINGS[symbol]["risk_buffer"])

        if action == "SELL":
            stop_loss = entry + risk_distance
            take_profit = entry - reward_distance
        else:
            stop_loss = entry - risk_distance
            take_profit = entry + reward_distance

        latest_ts = int(candles[-1].timestamp)
        reason = (
            f"model={self.model_path.name}, timeframe=5m, candles={len(candles)}, "
            f"latest_ts={latest_ts}, input_shape={self._input_data_shape(model_input)}"
        )
        return TradeForecast(
            symbol=symbol,
            timeframe=SOURCE_TIMEFRAME,
            action=action,
            confidence=round(confidence, 1),
            entry=_round_price(symbol, entry),
            stop_loss=_round_price(symbol, stop_loss),
            take_profit=_round_price(symbol, take_profit),
            expected_move=_round_price(symbol, expected_move),
            reason=reason,
        )
