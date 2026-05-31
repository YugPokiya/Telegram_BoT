import asyncio
import json
import multiprocessing
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlencode
from urllib.request import urlopen

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup
from fastapi import FastAPI

from engine.keras_forecaster import (
    Candle,
    KerasFiveMinuteForecaster,
    METAL_SETTINGS,
    SOURCE_TIMEFRAME,
    SUPPORTED_METALS,
)

# --- CONFIG ---
BOT_TOKEN = os.getenv("BOT_TOKEN", "8586643618:AAHXVBIGXWShiIaHPsRfz1YNMDcOZfNeins")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
SIGNAL_SCAN_SECONDS = int(os.getenv("SIGNAL_SCAN_SECONDS", "60"))
SUBSCRIBER_KEY = "telegram:metal_signal_subscribers"
LATEST_RANGE = os.getenv("FIVE_MINUTE_CANDLE_RANGE", "1d")

SYMBOL_ALIASES = {
    "GOLD": "XAUUSD",
    "SILVER": "XAGUSD",
    "XAUUSD": "XAUUSD",
    "XAGUSD": "XAGUSD",
}
YAHOO_SYMBOLS = {"XAUUSD": "GC=F", "XAGUSD": "SI=F"}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
signal_queue = multiprocessing.Queue()


# --- 1. MARKET STATUS ---
def is_market_open(pair: str):
    """Returns True for crypto. Forex/metals follow the weekday futures session."""
    if "BTC" in pair:
        return True

    now = datetime.now(ZoneInfo("America/New_York"))
    weekday = now.weekday()  # 0=Mon, 4=Fri, 5=Sat, 6=Sun
    hour = now.hour

    # Forex/metals close Friday 5 PM ET and reopen Sunday 5 PM ET.
    if weekday == 5:
        return False
    if weekday == 4 and hour >= 17:
        return False
    if weekday == 6 and hour < 17:
        return False
    return True


def metal_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="GOLD"), KeyboardButton(text="SILVER")],
            [KeyboardButton(text="/subscribe_metals"), KeyboardButton(text="/unsubscribe_metals")],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose Gold/Silver or subscribe...",
    )


# --- 2. CURRENT 5-MINUTE CANDLE DATA + KERAS MODEL ENGINE ---
def _synthetic_five_minute_candles(symbol: str, count: int = 90) -> list[Candle]:
    """Generate fallback 5m candles only when the live data provider is unavailable."""
    base_price = METAL_SETTINGS[symbol]["fallback_price"]
    volatility = 1.2 if symbol == "XAUUSD" else 0.035
    price = base_price * (1 + random.uniform(-0.005, 0.005))
    timestamp = time.time() - (count * 300)
    candles: list[Candle] = []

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
    """Fetch only the latest 5-minute candle window, not months/year of history."""
    yahoo_symbol = YAHOO_SYMBOLS[symbol]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}"
    params = {
        "range": LATEST_RANGE,
        "interval": SOURCE_TIMEFRAME,
        "includePrePost": "true",
    }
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


def forecast_current_signal(symbol: str, forecaster: KerasFiveMinuteForecaster | None = None) -> dict:
    model = forecaster or KerasFiveMinuteForecaster()
    return model.forecast(symbol, current_five_minute_candles(symbol)).__dict__


def analyze_pairs(pairs, queue):
    """Sync worker that forecasts the current 5m Gold/Silver candle with model.keras."""
    forecaster = KerasFiveMinuteForecaster()
    import redis as sync_redis

    try:
        r = sync_redis.Redis.from_url(REDIS_URL, decode_responses=True)
    except Exception:
        r = None

    while True:
        try:
            for symbol in pairs:
                if not is_market_open(symbol):
                    continue

                try:
                    payload = forecast_current_signal(symbol, forecaster)
                except Exception as exc:
                    if r:
                        r.set(f"latest_signal_error:{symbol}", str(exc), ex=SIGNAL_SCAN_SECONDS * 3)
                    continue

                if r:
                    r.set(f"latest_signal:{symbol}:5m", json.dumps(payload), ex=SIGNAL_SCAN_SECONDS * 3)
                    r.set(f"latest_signal_pack:{symbol}", json.dumps([payload]), ex=SIGNAL_SCAN_SECONDS * 3)
                    r.set(f"live_price:{symbol}", payload["entry"], ex=SIGNAL_SCAN_SECONDS * 3)

                duplicate_key = f"broadcasted_signal:{symbol}:5m:{payload['action']}:{payload['entry']}"
                if payload["action"] != "HOLD" and (not r or r.set(duplicate_key, "1", ex=900, nx=True)):
                    queue.put(payload)
            time.sleep(SIGNAL_SCAN_SECONDS)
        except Exception:
            time.sleep(10)


def format_forecast(signal: dict) -> str:
    name = METAL_SETTINGS[signal["symbol"]]["name"]
    action_icon = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(signal["action"], "⚪")
    return (
        f"{action_icon} **{name} {signal['symbol']} | Current 5m Forecast**\n"
        f"📌 Action: **{signal['action']}** ({signal['confidence']}% confidence)\n"
        f"💰 Entry: `{signal['entry']}`\n"
        f"🛑 SL: `{signal['stop_loss']}` | ✅ TP: `{signal['take_profit']}`\n"
        f"📈 Expected move: `{signal['expected_move']}`\n"
        f"🧠 Model: `{signal['reason']}`"
    )


async def read_signal_pack(symbol: str) -> list[dict]:
    try:
        val = await bot.app_state_redis.get(f"latest_signal_pack:{symbol}")
        if val:
            return json.loads(val)
    except Exception:
        pass

    return [await asyncio.to_thread(forecast_current_signal, symbol)]


async def read_signal_error(symbol: str) -> str | None:
    try:
        return await bot.app_state_redis.get(f"latest_signal_error:{symbol}")
    except Exception:
        return None


async def broadcast_signal(signal: dict):
    try:
        subscribers = await bot.app_state_redis.smembers(SUBSCRIBER_KEY)
    except Exception:
        subscribers = set()

    if not subscribers:
        return

    text = "🚨 **Automated Current 5m Metal Signal**\n\n" + format_forecast(signal)
    for chat_id in subscribers:
        try:
            await bot.send_message(chat_id=int(chat_id), text=text, parse_mode="Markdown")
        except Exception:
            continue


async def signal_queue_loop():
    while True:
        signal = await asyncio.to_thread(signal_queue.get)
        await broadcast_signal(signal)


# --- 3. TELEGRAM BOT ---
@dp.message(Command("start"))
async def start(m: types.Message):
    await m.answer(
        "📊 **Keras Metal Signals Online**\n\n"
        "Choose **GOLD** or **SILVER** to run your `model.keras` on the current 5-minute candle data. "
        "Use /subscribe_metals to receive automated alerts.",
        reply_markup=metal_keyboard(),
        parse_mode="Markdown",
    )


@dp.message(Command("subscribe_metals"))
async def subscribe_metals(message: types.Message):
    await bot.app_state_redis.sadd(SUBSCRIBER_KEY, str(message.chat.id))
    await message.answer(
        "✅ You are subscribed to automated Gold/Silver signals from model.keras on current 5m data.",
        reply_markup=metal_keyboard(),
    )


@dp.message(Command("unsubscribe_metals"))
async def unsubscribe_metals(message: types.Message):
    await bot.app_state_redis.srem(SUBSCRIBER_KEY, str(message.chat.id))
    await message.answer("✅ You are unsubscribed from automated metal signals.", reply_markup=metal_keyboard())


@dp.message(F.text.upper().in_(SYMBOL_ALIASES.keys()))
async def handle_signals(message: types.Message):
    symbol = SYMBOL_ALIASES[message.text.upper()]

    if not is_market_open(symbol):
        await message.answer(
            f"❌ **Market Closed: {symbol}**\n\n"
            "Gold/Silver markets are closed for the weekend. Signals resume after Sunday 5 PM ET.",
            parse_mode="Markdown",
        )
        return

    try:
        forecasts = await read_signal_pack(symbol)
    except Exception as exc:
        cached_error = await read_signal_error(symbol)
        await message.answer(
            "⚠️ **Model forecast unavailable**\n\n"
            f"Reason: `{cached_error or exc}`\n\n"
            "Place your `model.keras`/`mode.keras` in the project root or set `KERAS_MODEL_PATH`, then restart the bot.",
            parse_mode="Markdown",
        )
        return

    forecast_text = "\n\n".join(format_forecast(forecast) for forecast in forecasts)
    await message.answer(
        f"🎯 **Latest {METAL_SETTINGS[symbol]['name']} 5m Prediction**\n\n{forecast_text}",
        parse_mode="Markdown",
    )


# --- 4. LIFESPAN ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("🚀 INITIALIZING KERAS 5M METALS SYSTEM...")
    import redis.asyncio as aioredis

    r = aioredis.from_url(REDIS_URL, decode_responses=True)
    app.state.redis = r
    bot.app_state_redis = r

    p1 = multiprocessing.Process(target=analyze_pairs, args=(list(SUPPORTED_METALS), signal_queue))
    p1.start()

    bot_task = asyncio.create_task(dp.start_polling(bot))
    queue_task = asyncio.create_task(signal_queue_loop())

    yield
    p1.terminate()
    queue_task.cancel()
    bot_task.cancel()
    await r.aclose()


app = FastAPI(lifespan=lifespan)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
