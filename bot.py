import os
import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
SYMBOL = "BTCUSDT"

def send_telegram(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=15)

def get_closes():
    url = "https://data-api.binance.vision/api/v3/klines"
    params = {"symbol": SYMBOL, "interval": "15m", "limit": 100}
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    return [float(k[4]) for k in r.json()]

def calculate_rsi(closes, period=14):
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

closes = get_closes()
rsi = calculate_rsi(closes)
price = closes[-1]
print(f"RSI: {rsi:.1f}, Price: {price}")

if rsi < 30:
    send_telegram(f"{SYMBOL}: RSI {rsi:.1f} (OVERSOLD)\nPrice: {price}\nPossible BUY zone. Stop loss recent swing low ke neeche.")
elif rsi > 70:
    send_telegram(f"{SYMBOL}: RSI {rsi:.1f} (OVERBOUGHT)\nPrice: {price}\nPossible SELL zone. Stop loss recent swing high ke upar.")

```python
send_telegram(f"Test: bot GitHub se chal raha hai. RSI {rsi:.1f}, Price {price}")
```
