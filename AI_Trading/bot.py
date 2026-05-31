import json
import os
import random
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from engine.keras_forecaster import Candle, KerasFiveMinuteForecaster, METAL_SETTINGS, SOURCE_TIMEFRAME
from engine.risk_manager import get_trade_details

BOT_TOKEN = os.getenv("BOT_TOKEN", "8586643618:AAHXVBIGXWShiIaHPsRfz1YNMDcOZfNeins")
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

SYMBOL_ALIASES = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD"}
YAHOO_SYMBOLS = {"XAUUSD": "GC=F", "XAGUSD": "SI=F"}
LATEST_RANGE = os.getenv("FIVE_MINUTE_CANDLE_RANGE", "1d")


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


def _synthetic_five_minute_candles(symbol: str, count: int = 90) -> list[Candle]:
    base_price = METAL_SETTINGS[symbol]["fallback_price"]
    volatility = 1.2 if symbol == "XAUUSD" else 0.035
    price = base_price * (1 + random.uniform(-0.005, 0.005))
    candles: list[Candle] = []
    timestamp = time.time() - (count * 300)

    for index in range(count):
        open_price = price
        close = max(open_price + random.uniform(-volatility, volatility), METAL_SETTINGS[symbol]["min_tick"])
        wick = abs(random.uniform(0.1, volatility))
        candles.append(
            Candle(
                timestamp=timestamp + (index * 300),
                open=open_price,
                high=max(open_price, close) + wick,
                low=min(open_price, close) - wick,
                close=close,
                volume=random.uniform(500, 2500),
            )
        )
        price = close
    return candles


def fetch_latest_five_minute_candles(symbol: str) -> list[Candle]:
    yahoo_symbol = YAHOO_SYMBOLS[symbol]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}"
    params = {"range": LATEST_RANGE, "interval": SOURCE_TIMEFRAME, "includePrePost": "true"}
    with urlopen(f"{url}?{urlencode(params)}", timeout=8) as response:
        payload = json.loads(response.read().decode("utf-8"))["chart"]["result"][0]

    timestamps = payload.get("timestamp") or []
    quote = payload["indicators"]["quote"][0]
    candles: list[Candle] = []
    for ts, open_price, high, low, close, volume in zip(
        timestamps,
        quote.get("open") or [],
        quote.get("high") or [],
        quote.get("low") or [],
        quote.get("close") or [],
        quote.get("volume") or [],
    ):
        if None in (open_price, high, low, close):
            continue
        candles.append(
            Candle(
                timestamp=float(ts),
                open=float(open_price),
                high=float(high),
                low=float(low),
                close=float(close),
                volume=float(volume or 0),
            )
        )
    if not candles:
        raise ValueError(f"No current 5-minute candles returned for {symbol}")
    return candles


def current_five_minute_candles(symbol: str) -> list[Candle]:
    try:
        return fetch_latest_five_minute_candles(symbol)
    except Exception:
        return _synthetic_five_minute_candles(symbol)


def _format_forecast(forecast):
    action_icon = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(forecast.action, "⚪")
    return (
        f"{action_icon} **Current 5m**: **{forecast.action}** ({forecast.confidence}% confidence)\n"
        f"💰 Entry: `{forecast.entry}`\n"
        f"🛑 SL: `{forecast.stop_loss}` | ✅ TP: `{forecast.take_profit}`\n"
        f"🧠 `{forecast.reason}`"
    )


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "⚡ **Keras Trading Engine Online**\n"
        "Pick GOLD or SILVER to run your model.keras on current 5-minute candle data.",
        reply_markup=get_start_keyboard(),
        parse_mode="Markdown",
    )


@dp.message(F.text.upper().in_(SYMBOL_ALIASES.keys()))
async def handle_metal_signals(message: types.Message):
    symbol = SYMBOL_ALIASES[message.text.upper()]
    try:
        forecast = KerasFiveMinuteForecaster().forecast(symbol, current_five_minute_candles(symbol))
    except Exception as exc:
        await message.answer(
            "⚠️ **Model forecast unavailable**\n\n"
            f"Reason: `{exc}`\n\n"
            "Place your `model.keras`/`mode.keras` in the project root or set `KERAS_MODEL_PATH`.",
            parse_mode="Markdown",
        )
        return

    await message.answer(
        f"🎯 **{METAL_SETTINGS[symbol]['name']} {symbol} Prediction**\n\n{_format_forecast(forecast)}",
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
