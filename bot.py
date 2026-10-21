import os
import json
import time
import requests
import pandas as pd

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

BASE = "https://data-api.binance.vision/api/v3"
TOP_N = 30
MIN_SCORE = 3
COOLDOWN_HOURS = 4
STATE_FILE = "state.json"

STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "USDE", "XUSD", "BUSD", "AEUR"}


def send_telegram(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=15)


def get_top_symbols():
    r = requests.get(f"{BASE}/ticker/24hr", timeout=20)
    r.raise_for_status()
    rows = []
    for t in r.json():
        s = t["symbol"]
        if not s.endswith("USDT"):
            continue
        base = s[:-4]
        if base in STABLES or base.endswith("UP") or base.endswith("DOWN"):
            continue
        rows.append((s, float(t["quoteVolume"])))
    rows.sort(key=lambda x: x[1], reverse=True)
    return [s for s, _ in rows[:TOP_N]]


def get_df(symbol):
    r = requests.get(
        f"{BASE}/klines",
        params={"symbol": symbol, "interval": "15m", "limit": 250},
        timeout=20,
    )
    r.raise_for_status()
    df = pd.DataFrame(r.json(), columns=[
        "t", "open", "high", "low", "close", "volume",
        "ct", "qv", "n", "tb", "tq", "i",
    ])
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    return df


def add_indicators(df):
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()

    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss
    df["rsi"] = 100 - (100 / (1 + rs))

    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()

    df["vol_avg"] = df["volume"].rolling(20).mean()

    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean()
    return df


def analyze(df):
    last = df.iloc[-1]
    prev = df.iloc[-2]

    buy, sell = [], []

    # 1) Trend
    if last["ema50"] > last["ema200"] and last["close"] > last["ema50"]:
        buy.append("Trend upar hai (EMA50 EMA200 ke upar)")
    elif last["ema50"] < last["ema200"] and last["close"] < last["ema50"]:
        sell.append("Trend neeche hai (EMA50 EMA200 ke neeche)")

    # 2) RSI
    if 40 <= last["rsi"] <= 65 and last["rsi"] > prev["rsi"]:
        buy.append(f"RSI {last['rsi']:.0f}, upar ja raha hai")
    elif 35 <= last["rsi"] <= 60 and last["rsi"] < prev["rsi"]:
        sell.append(f"RSI {last['rsi']:.0f}, neeche ja raha hai")
    if last["rsi"] < 30:
        buy.append(f"RSI {last['rsi']:.0f}, oversold")
    elif last["rsi"] > 70:
        sell.append(f"RSI {last['rsi']:.0f}, overbought")

    # 3) MACD
    if last["macd"] > last["macd_signal"] and prev["macd"] <= prev["macd_signal"]:
        buy.append("MACD ne abhi upar cross kiya")
    elif last["macd"] < last["macd_signal"] and prev["macd"] >= prev["macd_signal"]:
        sell.append("MACD ne abhi neeche cross kiya")
    elif last["macd"] > last["macd_signal"] and last["macd"] > prev["macd"]:
        buy.append("MACD upar aur mazboot ho raha hai")
    elif last["macd"] < last["macd_signal"] and last["macd"] < prev["macd"]:
        sell.append("MACD neeche aur kamzor ho raha hai")

    # 4) Volume spike
    if last["volume"] > 1.5 * last["vol_avg"]:
        if last["close"] > last["open"]:
            buy.append("Volume spike, kharidari ke saath")
        else:
            sell.append("Volume spike, bikwali ke saath")

    return buy, sell, last


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def main():
    state = load_state()
    now = time.time()
    signals = []

    for symbol in get_top_symbols():
        try:
            df = add_indicators(get_df(symbol))
            if len(df) < 210 or pd.isna(df.iloc[-1]["ema200"]):
                continue
            buy, sell, last = analyze(df)
        except Exception as e:
            print(f"{symbol}: error {e}")
            continue

        price = last["close"]
        atr = last["atr"]

        if len(buy) >= MIN_SCORE and len(buy) > len(sell):
            side, reasons, score = "BUY", buy, len(buy)
            sl = price - 1.5 * atr
            tp1 = price + 1.5 * atr
            tp2 = price + 3.0 * atr
        elif len(sell) >= MIN_SCORE and len(sell) > len(buy):
            side, reasons, score = "SELL", sell, len(sell)
            sl = price + 1.5 * atr
            tp1 = price - 1.5 * atr
            tp2 = price - 3.0 * atr
        else:
            continue

        key = f"{symbol}_{side}"
        if now - state.get(key, 0) < COOLDOWN_HOURS * 3600:
            continue

        signals.append((score, symbol, side, price, sl, tp1, tp2, reasons, key))

    signals.sort(key=lambda x: x[0], reverse=True)

    for score, symbol, side, price, sl, tp1, tp2, reasons, key in signals[:5]:
        msg = (
            f"{symbol} {side} (score {score}/4)\n"
            f"Entry: {price:.6g}\n"
            f"Stop loss: {sl:.6g}\n"
            f"TP1: {tp1:.6g}\n"
            f"TP2: {tp2:.6g}\n\n"
            f"Wajah:\n- " + "\n- ".join(reasons) + "\n\n"
            f"Guide: TP1 pe aadhi position band karke SL ko entry pe le aana. "
            f"Risk apne paise ka 1-2 percent se zyada mat rakhna. "
            f"Yeh guarantee nahi hai, sirf ek analysis hai."
        )
        send_telegram(msg)
        print(msg)
        state[key] = now

    if not signals:
        print("Abhi koi mazboot signal nahi.")

    save_state(state)


main()
