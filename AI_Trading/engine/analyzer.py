import time
import random
from multiprocessing import Queue

# Shared Queue (imported or passed via main)
# Inside your analyze_pairs function
def analyze_pairs(pairs, queue):
    import redis
    # Sync redis client for the separate process
    r = redis.Redis(host='localhost', port=6379, db=0, decode_responses=True)
    
    while True:
        for pair in pairs:
            # ELITE MOVE: Update Redis with the "Live" price immediately
            # In production, fetch from Finnhub or Binance API here
            live_price = round(random.uniform(1.08, 1.09) if "EUR" in pair else random.uniform(65000, 70000), 5)
            
            # Save to Redis with a 60-second expiry (so data stays fresh)
            r.set(f"live_price:{pair}", live_price, ex=60)
            
            # Only push to queue if a "Signal" (Buy/Sell) is detected
            if random.random() > 0.95:
                queue.put({"pair": pair, "price": live_price, "action": "BUY"})
        time.sleep(1)