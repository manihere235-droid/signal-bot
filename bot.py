import os
import json
import time
import hmac
import hashlib
import requests
import pandas as pd

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ.get("BINANCE_API_KEY", "")
API_SECRET = os.environ.get("BINANCE_API_SECRET", "")

SPOT = "https://data-api.binance.vision/api/v3"
BYBIT = "https://api.bybit.com/v5/market/kline"
SPOT_PRIVATE = "https://api.binance.com/api/v3"

TOP_N = 30
MIN_SCORE = 3
COOLDOWN_HOURS = 4
RISK_PERCENT = 1.0
MAX_LEVERAGE = 3
DEFAULT_BALANCE = 100.0
STATE_FILE = "state.json"

STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "USDE", "XUSD", "BUSD", "AEUR"}


def send_telegram(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=15)


def get_spot_balance():
    if not API_KEY or not API_SECRET:
        return None, {}
    try:
        ts = int(time.time() * 1000)
        query = f"timestamp={ts}&recvWindow=10000"
        sig = hmac.new(API_SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
        r = requests.get(
            f"{SPOT_PRIVATE}/account?{query}&signature={sig}",
            headers={"X-MBX-APIKEY": API_KEY},
            timeout=20,
        )
        r.raise_for_status()
        holdings = {}
        usdt = 0.0
        for b in r.json()["balances"]:
            amt = float(b["free"]) + float(b["locked"])
            if amt > 0:
                holdings[b["asset"]] = amt
                if b["asset"] == "USDT":
                    usdt = amt
        return usdt, holdings
    except Exception as e:
        print("Balance error:", e)
        return None, {}


def get_top_symbols():
    r = requests.get(f"{SPOT}/ticker/24hr", timeout=20)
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


def get_df(base_url, symbol):
    r = requests.get(
        f"{base_url}/klines",
        params={"symbol": symbol, "interval": "15m", "limit": 250},
        timeout=20,
    )
    r.raise_for_status()
    df = pd.DataFrame(r.json()).iloc[:, :6]
    df.columns = ["t", "open", "high", "low", "close", "volume"]
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    return df


def get_df_bybit(symbol):
    r = requests.get(
        BYBIT,
        params={"category": "linear", "symbol": symbol, "interval": "15", "limit": 250},
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("retCode") != 0 or not data["result"]["list"]:
        raise ValueError(f"bybit no data {symbol}")
    rows = list(reversed(data["result"]["list"]))
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["t", "open", "high", "low", "close", "volume"]
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    return df


def add_indicators(df):
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - (100 / (1 + gain / loss))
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

    if last["ema50"] > last["ema200"] and last["close"] > last["ema50"]:
        buy.append("Trend upar hai (EMA50 EMA200 ke upar)")
    elif last["ema50"] < last["ema200"] and last["close"] < last["ema50"]:
        sell.append("Trend neeche hai (EMA50 EMA200 ke neeche)")

    if 40 <= last["rsi"] <= 65 and last["rsi"] > prev["rsi"]:
        buy.append(f"RSI {last['rsi']:.0f}, upar ja raha hai")
    elif 35 <= last["rsi"] <= 60 and last["rsi"] < prev["rsi"]:
        sell.append(f"RSI {last['rsi']:.0f}, neeche ja raha hai")
    if last["rsi"] < 30:
        buy.append(f"RSI {last['rsi']:.0f}, oversold")
    elif last["rsi"] > 70:
        sell.append(f"RSI {last['rsi']:.0f}, overbought")

    if last["macd"] > last["macd_signal"] and prev["macd"] <= prev["macd_signal"]:
        buy.append("MACD ne abhi upar cross kiya")
    elif last["macd"] < last["macd_signal"] and prev["macd"] >= prev["macd_signal"]:
        sell.append("MACD ne abhi neeche cross kiya")
    elif last["macd"] > last["macd_signal"] and last["macd"] > prev["macd"]:
        buy.append("MACD upar aur mazboot ho raha hai")
    elif last["macd"] < last["macd_signal"] and last["macd"] < prev["macd"]:
        sell.append("MACD neeche aur kamzor ho raha hai")

    if last["volume"] > 1.5 * last["vol_avg"]:
        if last["close"] > last["open"]:
            buy.append("Volume spike, kharidari ke saath")
        else:
            sell.append("Volume spike, bikwali ke saath")

    return buy, sell, last


def build_signal(df):
    buy, sell, last = analyze(df)
    price = last["close"]
    atr = last["atr"]
    if len(buy) >= MIN_SCORE and len(buy) > len(sell):
        return {
            "side": "BUY", "reasons": buy, "score": len(buy), "price": price,
            "sl": price - 1.5 * atr, "tp1": price + 1.5 * atr, "tp2": price + 3.0 * atr,
        }
    if len(sell) >= MIN_SCORE and len(sell) > len(buy):
        return {
            "side": "SELL", "reasons": sell, "score": len(sell), "price": price,
            "sl": price + 1.5 * atr, "tp1": price - 1.5 * atr, "tp2": price - 3.0 * atr,
        }
    return None


def size_text(sig, balance, leverage_cap):
    note = ""
    if balance is None or balance <= 0:
        balance = DEFAULT_BALANCE
        note = f"\n(Maan liya ke balance {DEFAULT_BALANCE:.0f} USDT hai. Apna asli balance ho to risk usi hisaab se badlo.)"
    risk_usd = balance * RISK_PERCENT / 100
    dist = abs(sig["price"] - sig["sl"])
    if dist <= 0:
        return ""
    qty = risk_usd / dist
    notional = qty * sig["price"]
    lev = max(1, min(leverage_cap, int(notional / balance) + 1))
    margin = notional / lev
    return (
        f"Risk: {RISK_PERCENT}% = {risk_usd:.2f} USDT\n"
        f"Position size: {qty:.6g} coin (~{notional:.2f} USDT)\n"
        f"Leverage: {lev}x, margin ~{margin:.2f} USDT"
        + note
    )


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def fmt(sig, symbol, market, sizing, extra=""):
    label = sig["side"]
    if market == "FUTURES":
        label = "LONG" if sig["side"] == "BUY" else "SHORT"
    return (
        f"[{market}] {symbol} {label} (score {sig['score']}/4)\n"
        f"Entry: {sig['price']:.6g}\n"
        f"Stop loss: {sig['sl']:.6g}\n"
        f"TP1: {sig['tp1']:.6g}\n"
        f"TP2: {sig['tp2']:.6g}\n\n"
        f"{sizing}\n{extra}\n"
        f"Wajah:\n- " + "\n- ".join(sig["reasons"]) + "\n\n"
        f"Guide: TP1 par aadhi position band karo aur SL entry par le aao. "
        f"Guarantee nahi hai, sirf analysis hai."
    )


def main():
    state = load_state()
    now = time.time()
    usdt, holdings = get_spot_balance()
    results = []
    fut_ok = True

    for symbol in get_top_symbols():
        base = symbol[:-4]

        try:
            sig = build_signal(add_indicators(get_df(SPOT, symbol)))
        except Exception as e:
            print(f"{symbol} spot error: {e}")
            sig = None

        if sig:
            if sig["side"] == "BUY":
                key = f"SPOT_{symbol}_BUY"
                if now - state.get(key, 0) >= COOLDOWN_HOURS * 3600:
                    sizing = size_text(sig, usdt, 1)
                    if usdt is not None and usdt < 6:
                        sizing += "\nNote: USDT balance bahut kam hai."
                    results.append((sig["score"], fmt(sig, symbol, "SPOT", sizing), key))
            else:
                if base in holdings:
                    key = f"SPOT_{symbol}_SELL"
                    if now - state.get(key, 0) >= COOLDOWN_HOURS * 3600:
                        extra = f"Aapke paas {holdings[base]:.6g} {base} hai, bechne par vichar karo."
                        results.append((sig["score"], fmt(sig, symbol, "SPOT", "", extra), key))

        if fut_ok:
            try:
                fsig = build_signal(add_indicators(get_df_bybit(symbol)))
            except Exception as e:
                print(f"{symbol} futures error: {e}")
                fsig = None
                if "451" in str(e) or "403" in str(e):
                    fut_ok = False

            if fsig:
                key = f"FUT_{symbol}_{fsig['side']}"
                if now - state.get(key, 0) >= COOLDOWN_HOURS * 3600:
                    sizing = size_text(fsig, usdt, MAX_LEVERAGE)
                    results.append((fsig["score"], fmt(fsig, symbol, "FUTURES", sizing), key))

    results.sort(key=lambda x: x[0], reverse=True)
    for score, msg, key in results[:5]:
        send_telegram(msg)
        print(msg)
        state[key] = now

    if not results:
        print("Abhi koi mazboot signal nahi.")
    if not fut_ok:
        print("Futures data block hai (Bybit 451/403).")

    save_state(state)


main()
