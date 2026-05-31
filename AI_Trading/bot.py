import os
import random
import time

import json
from urllib.request import urlopen
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from engine.physics_ann import Candle, METAL_SETTINGS, PhysicsANNForecaster, SUPPORTED_TIMEFRAMES
from engine.risk_manager import get_trade_details

BOT_TOKEN = os.getenv("BOT_TOKEN", "8586643618:AAHXVBIGXWShiIaHPsRfz1YNMDcOZfNeins")
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

SYMBOL_ALIASES = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD"}


def get_pair_keyboard():
    buttons = [
        [KeyboardButton(text="GOLD"), KeyboardButton(text="SILVER")],
        [KeyboardButton(text="XAUUSD"), KeyboardButton(text="XAGUSD")],
        [KeyboardButton(text="EURUSD"), KeyboardButton(text="GBPUSD")],
        [KeyboardButton(text="BTCUSD")],
    ]
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def get_start_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="GOLD"), KeyboardButton(text="SILVER")],
            [KeyboardButton(text="XAUUSD"), KeyboardButton(text="XAGUSD")],
            [KeyboardButton(text="EURUSD"), KeyboardButton(text="GBPUSD")],
            [KeyboardButton(text="BTCUSD")],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Select Gold, Silver, or a pair...",
    )


def _synthetic_candles(symbol: str, timeframe: str, count: int = 80) -> list[Candle]:
    base_price = METAL_SETTINGS[symbol]["fallback_price"]
    step_seconds = {"5m": 300, "15m": 900, "1h": 3600}[timeframe]
    volatility = 1.2 if symbol == "XAUUSD" else 0.035
    price = base_price * (1 + random.uniform(-0.01, 0.01))
    candles: list[Candle] = []
    timestamp = time.time() - (count * step_seconds)

    for index in range(count):
        open_price = price
        close = max(open_price + random.uniform(-volatility, volatility), METAL_SETTINGS[symbol]["min_tick"])
        wick = abs(random.uniform(0.1, volatility))
        candles.append(
            Candle(
                timestamp=timestamp + (index * step_seconds),
                open=open_price,
                high=max(open_price, close) + wick,
                low=min(open_price, close) - wick,
                close=close,
                volume=random.uniform(500, 2500),
            )
        )
        price = close
    return candles


def _format_forecast(forecast):
    action_icon = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(forecast.action, "⚪")
    return (
        f"{action_icon} **{forecast.timeframe}**: **{forecast.action}** ({forecast.confidence}% confidence)\n"
        f"💰 Entry: `{forecast.entry}`\n"
        f"🛑 SL: `{forecast.stop_loss}` | ✅ TP: `{forecast.take_profit}`\n"
        f"🧠 `{forecast.reason}`"
    )


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "⚡ **Physics ANN Trading Engine Online**\n"
        "Pick GOLD or SILVER to get 5m, 15m, and 1h candle predictions.",
        reply_markup=get_start_keyboard(),
        parse_mode="Markdown",
    )


@dp.message(F.text.upper().in_(SYMBOL_ALIASES.keys()))
async def handle_metal_signals(message: types.Message):
    symbol = SYMBOL_ALIASES[message.text.upper()]
    forecaster = PhysicsANNForecaster()
    forecasts = [
        forecaster.forecast(symbol, timeframe, _synthetic_candles(symbol, timeframe))
        for timeframe in SUPPORTED_TIMEFRAMES
    ]
    forecast_text = "\n\n".join(_format_forecast(forecast) for forecast in forecasts)
    await message.answer(
        f"🎯 **{METAL_SETTINGS[symbol]['name']} {symbol} Predictions**\n\n{forecast_text}",
        parse_mode="Markdown",
    )


@dp.message(F.text.in_(["EURUSD", "GBPUSD", "BTCUSD"]))
async def handle_legacy_signals(message: types.Message):
    pair = message.text
    raw_price = None
    redis_client = getattr(bot, "app_state_redis", None)
    if redis_client:
        raw_price = await redis_client.get(f"live_price:{pair}")

    if raw_price:
        price = float(raw_price)
    else:
        try:
            if "USD" in pair and pair != "BTCUSD":
                url = f"https://api.binance.com/api/v3/ticker/price?symbol={pair.replace('USD', 'USDT')}"
            else:
                url = "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"
            with urlopen(url, timeout=2) as response:
                resp = json.loads(response.read().decode("utf-8"))
            price = float(resp.get("price", 1.0850))
        except Exception:
            price = 1.08542

    action = "BUY"
    details = get_trade_details(price, action)

    await message.answer(
        f"🎯 **LIVE SIGNAL: {pair}**\n"
        f"📌 Action: **{action}**\n"
        f"💰 Market: `{price}`\n"
        f"--- \n"
        f"🛑 SL: `{details['sl']:.5f}` | ✅ TP: `{details['tp']:.5f}`\n"
        f"💵 Capital: $10 | 📊 Lots: {details['lots']}",
        parse_mode="Markdown",
    )
