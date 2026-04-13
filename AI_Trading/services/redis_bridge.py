import asyncio
import json
from multiprocessing import Queue
import redis.asyncio as aioredis

signal_queue = Queue()

async def redis_bridge(r_client: aioredis.Redis):
    while True:
        if not signal_queue.empty():
            signal = signal_queue.get_nowait()
            await r_client.publish("forex_signals", json.dumps(signal))
        await asyncio.sleep(0.01)