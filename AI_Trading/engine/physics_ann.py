"""Physics-inspired ANN-style signal engine for metals.

The engine intentionally avoids heavyweight ML dependencies so it can run inside the
Telegram bot process.  It accepts OHLC candles, extracts momentum/volatility features,
and produces BUY/SELL/HOLD forecasts for 5m, 15m, and 1h candles.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import exp
from statistics import fmean
from typing import Iterable, Sequence


SUPPORTED_METALS = ("XAUUSD", "XAGUSD")
SUPPORTED_TIMEFRAMES = ("5m", "15m", "1h")


@dataclass(frozen=True)
class Candle:
    """Minimal OHLCV candle used by the forecasting model."""

    timestamp: float
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class TradeForecast:
    """Actionable forecast returned to the Telegram layer."""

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
        "risk_buffer": {"5m": 2.0, "15m": 3.5, "1h": 7.5},
    },
    "XAGUSD": {
        "name": "Silver",
        "min_tick": 0.001,
        "fallback_price": 30.0,
        "risk_buffer": {"5m": 0.05, "15m": 0.09, "1h": 0.18},
    },
}


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + exp(-max(min(value, 30.0), -30.0)))


def _round_price(symbol: str, price: float) -> float:
    tick = METAL_SETTINGS[symbol]["min_tick"]
    decimals = 3 if tick < 0.01 else 2
    return round(price, decimals)


def _closes(candles: Sequence[Candle]) -> list[float]:
    return [c.close for c in candles]


def _ema(values: Sequence[float], period: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (period + 1.0)
    ema = values[0]
    for value in values[1:]:
        ema = (value * alpha) + (ema * (1.0 - alpha))
    return ema


def _atr(candles: Sequence[Candle], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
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


def _normalize(value: float, scale: float) -> float:
    if scale <= 0:
        return 0.0
    return max(min(value / scale, 5.0), -5.0)


class PhysicsANNForecaster:
    """Lightweight forecast model inspired by force, acceleration, and energy.

    It is not a broker execution system and does not place orders.  It converts
    market candles into Telegram-friendly trade signals that a human or a separate
    executor can review.
    """

    timeframe_weights = {
        "5m": {"momentum": 0.36, "acceleration": 0.24, "trend": 0.22, "energy": 0.10, "mean_revert": -0.08},
        "15m": {"momentum": 0.30, "acceleration": 0.20, "trend": 0.32, "energy": 0.08, "mean_revert": -0.10},
        "1h": {"momentum": 0.22, "acceleration": 0.14, "trend": 0.46, "energy": 0.06, "mean_revert": -0.12},
    }

    confidence_floor = 0.56

    def forecast(self, symbol: str, timeframe: str, candles: Sequence[Candle]) -> TradeForecast:
        symbol = symbol.upper()
        if symbol not in SUPPORTED_METALS:
            raise ValueError(f"Unsupported metal symbol: {symbol}")
        if timeframe not in SUPPORTED_TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if len(candles) < 20:
            raise ValueError("At least 20 candles are required for a forecast")

        closes = _closes(candles)
        entry = closes[-1]
        atr = max(_atr(candles), METAL_SETTINGS[symbol]["min_tick"])
        short_ema = _ema(closes[-12:], 8)
        long_ema = _ema(closes[-30:], 21)
        recent_returns = [b - a for a, b in zip(closes[-8:-1], closes[-7:])]
        momentum = fmean(recent_returns) if recent_returns else 0.0
        acceleration = (closes[-1] - closes[-2]) - (closes[-2] - closes[-3])
        trend = short_ema - long_ema
        displacement = entry - fmean(closes[-20:])
        energy = abs(momentum) * max((candles[-1].volume or 1.0), 1.0) ** 0.5

        features = {
            "momentum": _normalize(momentum, atr),
            "acceleration": _normalize(acceleration, atr),
            "trend": _normalize(trend, atr),
            "energy": _normalize(energy, atr * 5.0),
            "mean_revert": _normalize(displacement, atr * 3.0),
        }
        weights = self.timeframe_weights[timeframe]
        score = sum(features[name] * weight for name, weight in weights.items())
        probability = _sigmoid(score)

        if probability >= self.confidence_floor:
            action = "BUY"
            confidence = probability
        elif probability <= (1.0 - self.confidence_floor):
            action = "SELL"
            confidence = 1.0 - probability
        else:
            action = "HOLD"
            confidence = max(probability, 1.0 - probability)

        expected_move = max(abs(score) * atr, METAL_SETTINGS[symbol]["risk_buffer"][timeframe])
        risk_distance = max(atr * 1.4, METAL_SETTINGS[symbol]["risk_buffer"][timeframe])
        reward_distance = risk_distance * 2.0

        if action == "SELL":
            stop_loss = entry + risk_distance
            take_profit = entry - reward_distance
        else:
            stop_loss = entry - risk_distance
            take_profit = entry + reward_distance

        reason = (
            f"momentum={features['momentum']:.2f}, trend={features['trend']:.2f}, "
            f"acceleration={features['acceleration']:.2f}, atr={atr:.3f}"
        )
        return TradeForecast(
            symbol=symbol,
            timeframe=timeframe,
            action=action,
            confidence=round(confidence * 100.0, 1),
            entry=_round_price(symbol, entry),
            stop_loss=_round_price(symbol, stop_loss),
            take_profit=_round_price(symbol, take_profit),
            expected_move=_round_price(symbol, expected_move),
            reason=reason,
        )

    def forecast_all(self, symbol: str, candles_by_timeframe: dict[str, Sequence[Candle]]) -> list[TradeForecast]:
        return [self.forecast(symbol, timeframe, candles_by_timeframe[timeframe]) for timeframe in SUPPORTED_TIMEFRAMES]


def candles_from_closes(closes: Iterable[float], start_timestamp: float = 0.0, step_seconds: int = 300) -> list[Candle]:
    """Build simple candles from closes; useful for tests and API fallbacks."""
    candles: list[Candle] = []
    previous = None
    for index, close in enumerate(closes):
        open_price = previous if previous is not None else close
        high = max(open_price, close)
        low = min(open_price, close)
        candles.append(
            Candle(
                timestamp=start_timestamp + (index * step_seconds),
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=1.0,
            )
        )
        previous = close
    return candles
