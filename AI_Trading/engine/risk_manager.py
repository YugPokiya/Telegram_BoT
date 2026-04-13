def get_trade_details(entry_price: float, action: str):
    """Calculate SL, TP, and Lot Size for $10 account"""
    capital = 10.0
    risk_per_trade = 0.20 # 2% Risk
    pip_value_01_lot = 0.10 # Micro lot pip value
    
    sl_pips = 15
    tp_pips = 45 # 1:3 RR
    
    if action == "BUY":
        sl = entry_price - (sl_pips * 0.0001)
        tp = entry_price + (tp_pips * 0.0001)
    else:
        sl = entry_price + (sl_pips * 0.0001)
        tp = entry_price - (tp_pips * 0.0001)
        
    return {
        "sl": round(sl, 5),
        "tp": round(tp, 5),
        "lots": 0.01, # Clamped for $10
        "risk": risk_per_trade
    }