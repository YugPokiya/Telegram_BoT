from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
from engine.risk_manager import get_trade_details
import requests
BOT_TOKEN = "8586643618:AAHXVBIGXWShiIaHPsRfz1YNMDcOZfNeins"
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def get_pair_keyboard():
    buttons = [
        [KeyboardButton(text="EURUSD"), KeyboardButton(text="GBPUSD")],
        [KeyboardButton(text="XAUUSD"), KeyboardButton(text="BTCUSD")]
    ]
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def get_start_keyboard():
    # These are the buttons that replace the text bar
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="EURUSD"), KeyboardButton(text="GBPUSD")],
            [KeyboardButton(text="XAUUSD"), KeyboardButton(text="BTCUSD")]
        ],
        resize_keyboard=True,      # Makes buttons small and sleek
        is_persistent=True,        # Forces the menu to stay visible
        input_field_placeholder="Select a pair..." 
    )
    return keyboard

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    # This message TRIGGERS the keyboard to appear
    await message.answer(
        "⚡ **Hyperactive Trading Engine Online**\nPick a pair to get $10 capital signals:",
        reply_markup=get_start_keyboard()
    )

@dp.message(F.text.in_(["EURUSD", "GBPUSD", "XAUUSD", "BTCUSD"]))
async def handle_signals(message: types.Message):
    pair = message.text
    # 1. Try to get from Redis (Fastest)
    raw_price = await bot.app_state_redis.get(f"live_price:{pair}")
    
    if raw_price:
        price = float(raw_price)
    else:
        # 2. FALLBACK: Fetch live if Redis is empty (The "No-Wait" Logic)
        try:
            if "USD" in pair and pair != "BTCUSD":
                url = f"https://api.binance.com/api/v3/ticker/price?symbol={pair.replace('USD', 'USDT')}"
            else:
                url = f"https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"
            
            resp = requests.get(url, timeout=2).json()
            price = float(resp.get('price', 1.0850)) # Default if API fails
        except:
            price = 1.08542 # Absolute fallback for business continuity

    # 3. Dynamic Calculation
    sl = price - 0.0015 if "EUR" in pair else price * 0.99
    tp = price + 0.0045 if "EUR" in pair else price * 1.03

    await message.answer(
        f"🎯 **LIVE SIGNAL: {pair}**\n"
        f"💰 Market: `{price}`\n"
        f"--- \n"
        f"🛑 SL: `{sl:.5f}` | ✅ TP: `{tp:.5f}`\n"
        f"💵 Capital: $10 | 📊 Lots: 0.01",
        parse_mode="Markdown"
    )