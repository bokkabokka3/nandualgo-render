import json
import os
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

# ==============================================================================
# 1. CONFIGURATION
# ==============================================================================
FIREBASE_BASE = "https://nandu-algo-default-rtdb.firebaseio.com"
BINANCE_BASE = "https://data-api.binance.vision/api/v3/klines"

BTC_SYMBOL = "BTCUSDT"
BTC_INTERVAL = "4h"

GOLD_SYMBOL = "PAXGUSDT"
GOLD_INTERVAL = "1h"

SCAN_INTERVAL_SEC = 60  # Run full scan every 60 seconds
MAX_SLOTS = 2
INITIAL_BALANCE = 10000.0

BULL_WORDS = [
    "surge", "rally", "bull", "bullish", "soar", "jump", "gain", "high",
    "record", "ath", "inflow", "etf", "approve", "adoption", "buy", "breakout",
    "rise", "up", "boost", "growth", "profit", "support", "upgrade", "boom"
]
BEAR_WORDS = [
    "crash", "drop", "bear", "bearish", "plunge", "fall", "slump", "low",
    "outflow", "ban", "hack", "lawsuit", "sec", "sell", "dump", "decline",
    "down", "fear", "risk", "loss", "fraud", "scam", "liquidation", "warning"
]

# ==============================================================================
# 2. HTTP & FIREBASE HELPERS
# ==============================================================================
def fetch_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

def firebase_get(path):
    try:
        return fetch_json(f"{FIREBASE_BASE}/{path}.json")
    except Exception as e:
        print(f"[FB GET ERROR] {path}: {e}", flush=True)
        return None

def firebase_put(path, data):
    try:
        body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            f"{FIREBASE_BASE}/{path}.json",
            data=body,
            method="PUT",
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except Exception as e:
        print(f"[FB PUT ERROR] {path}: {e}", flush=True)
        return None

# ==============================================================================
# 3. TECHNICAL INDICATORS
# ==============================================================================
def fetch_klines(symbol, interval, limit=250):
    url = f"{BINANCE_BASE}?symbol={symbol}&interval={interval}&limit={limit}"
    raw = fetch_json(url, timeout=20)
    return [
        {
            "t": int(x[0]),
            "o": float(x[1]),
            "h": float(x[2]),
            "l": float(x[3]),
            "c": float(x[4]),
            "v": float(x[5]),
        }
        for x in raw
    ]

def ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    out[period - 1] = sum(values[:period]) / period
    for i in range(period, len(values)):
        out[i] = values[i] * k + out[i - 1] * (1.0 - k)
    return out

def atr_series(candles, period=14):
    out = [None] * len(candles)
    if len(candles) <= period:
        return out
    trs = [0.0]
    for i in range(1, len(candles)):
        tr = max(
            candles[i]["h"] - candles[i]["l"],
            abs(candles[i]["h"] - candles[i - 1]["c"]),
            abs(candles[i]["l"] - candles[i - 1]["c"]),
        )
        trs.append(tr)
    out[period] = sum(trs[1 : period + 1]) / period
    for i in range(period + 1, len(candles)):
        out[i] = (out[i - 1] * (period - 1) + trs[i]) / period
    return out

# ==============================================================================
# 4. ENGINE 1 (BTC 4H - C2_A) & ENGINE 2 (GOLD 1H - EMA 21/50 + EMA 200)
# ==============================================================================
def analyze_btc():
    cs = fetch_klines(BTC_SYMBOL, BTC_INTERVAL, limit=250)
    closes = [x["c"] for x in cs]
    vols = [x["v"] for x in cs]
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    atrs = atr_series(cs, 14)

    i = len(cs) - 2  # Last closed candle
    c = cs[i]
    avg_vol = sum(vols[i - 20 : i]) / 20.0 if i >= 20 else 1.0
    vol_ratio = c["v"] / avg_vol if avg_vol > 0 else 1.0

    prev_high = max(x["h"] for x in cs[i - 20 : i])
    prev_low = min(x["l"] for x in cs[i - 20 : i])

    signal = "HOLD"
    if e50[i] and e200[i] and atrs[i]:
        if c["c"] > prev_high and e50[i] > e200[i] and vol_ratio >= 1.15:
            signal = "BUY"
        elif c["c"] < prev_low and e50[i] < e200[i] and vol_ratio >= 1.15:
            signal = "SELL"

    atr_val = atrs[i] or 0.0
    sl = round(c["c"] - 1.8 * atr_val, 2) if signal == "BUY" else round(c["c"] + 1.8 * atr_val, 2) if signal == "SELL" else None
    tp = round(c["c"] + 3.0 * atr_val, 2) if signal == "BUY" else round(c["c"] - 3.0 * atr_val, 2) if signal == "SELL" else None

    payload = {
        "symbol": BTC_SYMBOL,
        "interval": BTC_INTERVAL,
        "close": round(cs[-1]["c"], 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atr_val, 2),
        "vol_ratio": round(vol_ratio, 2),
        "signal": signal,
        "sl": sl,
        "tp": tp,
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/BTCUSDT_4h", payload)
    return payload

def analyze_gold():
    cs = fetch_klines(GOLD_SYMBOL, GOLD_INTERVAL, limit=250)
    closes = [x["c"] for x in cs]
    e21 = ema_series(closes, 21)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    atrs = atr_series(cs, 14)

    i = len(cs) - 2  # Last closed candle
    c = cs[i]
    signal = "HOLD"
    if e21[i] and e50[i] and e200[i] and e21[i - 1] and e50[i - 1] and atrs[i]:
        if e21[i - 1] <= e50[i - 1] and e21[i] > e50[i] and c["c"] > e200[i]:
            signal = "BUY"
        elif e21[i - 1] >= e50[i - 1] and e21[i] < e50[i] and c["c"] < e200[i]:
            signal = "SELL"

    atr_val = atrs[i] or 0.0
    sl = round(c["c"] - 1.8 * atr_val, 2) if signal == "BUY" else round(c["c"] + 1.8 * atr_val, 2) if signal == "SELL" else None
    tp = round(c["c"] + 3.0 * atr_val, 2) if signal == "BUY" else round(c["c"] - 3.0 * atr_val, 2) if signal == "SELL" else None

    payload = {
        "symbol": GOLD_SYMBOL,
        "interval": GOLD_INTERVAL,
        "close": round(cs[-1]["c"], 2),
        "ema21": round(e21[i] or 0.0, 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atr_val, 2),
        "signal": signal,
        "sl": sl,
        "tp": tp,
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/PAXGUSDT_4h", payload)
    return payload

# ==============================================================================
# 5. SMART SLOT ROTATION (AUTO PAPER BOT)
# ==============================================================================
def update_paper_bot(btc, gold):
    state = firebase_get("paper_trade/state") or {}
    balance = float(state.get("balance", INITIAL_BALANCE))
    positions = state.get("positions", [])
    if not isinstance(positions, list):
        positions = []
    last_action = state.get("last_action", "Initialized")

    prices = {BTC_SYMBOL: btc["close"], GOLD_SYMBOL: gold["close"]}

    # 1. Check SL / TP exits on open positions
    remaining = []
    for p in positions:
        sym = p.get("symbol", BTC_SYMBOL)
        cur = prices.get(sym, p["entry"])
        side = p["side"]
        sl, tp = p.get("sl"), p.get("tp")
        hit_sl = (side == "BUY" and sl and cur <= sl) or (side == "SELL" and sl and cur >= sl)
        hit_tp = (side == "BUY" and tp and cur >= tp) or (side == "SELL" and tp and cur <= tp)
        if hit_sl or hit_tp:
            pnl = (cur - p["entry"]) * p["size"] if side == "BUY" else (p["entry"] - cur) * p["size"]
            balance += pnl
            reason = "TP Hit" if hit_tp else "SL Hit"
            last_action = f"{sym} {side} {reason} ({pnl:+.2f})"
        else:
            remaining.append(p)
    positions = remaining

    # 2. Smart Slot Entry & Rotation
    def open_slot(sym, data):
        nonlocal balance, positions, last_action
        sig = data["signal"]
        if sig not in ("BUY", "SELL"):
            return
        if any(p.get("symbol") == sym for p in positions):
            return

        # If both slots are full and new signal is from GOLD, rotate out worst BTC slot
        if len(positions) >= MAX_SLOTS and sym == GOLD_SYMBOL:
            btc_indices = [idx for idx, p in enumerate(positions) if p.get("symbol") == BTC_SYMBOL]
            if btc_indices:
                def calc_pnl(p):
                    cur = prices.get(p["symbol"], p["entry"])
                    return (cur - p["entry"]) * p["size"] if p["side"] == "BUY" else (p["entry"] - cur) * p["size"]
                worst_idx = min(btc_indices, key=lambda idx: calc_pnl(positions[idx]))
                old_p = positions.pop(worst_idx)
                realized = calc_pnl(old_p)
                balance += realized
                last_action = f"Rotated BTC({realized:+.2f}) -> GOLD {sig}"

        if len(positions) < MAX_SLOTS:
            slot_amt = balance / MAX_SLOTS
            entry = data["close"]
            size = slot_amt / entry if entry > 0 else 0
            positions.append({
                "symbol": sym,
                "side": sig,
                "entry": entry,
                "size": size,
                "sl": data["sl"],
                "tp": data["tp"],
                "opened_at": int(time.time()),
            })
            last_action = f"Opened {sym} {sig} @ ${entry:.2f}"

    open_slot(BTC_SYMBOL, btc)
    open_slot(GOLD_SYMBOL, gold)

    firebase_put("paper_trade/state", {
        "balance": round(balance, 2),
        "positions": positions,
        "last_action": last_action,
        "updated_at": int(time.time()),
    })

# ==============================================================================
# 6. TELUGU TRANSLATION & LIVE NEWS SENTIMENT
# ==============================================================================
def translate_to_telugu(text):
    if not text:
        return ""
    clean_text = text.split(" - ")[0].strip() if " - " in text else text.strip()

    # 1. Google Translate API
    try:
        q = urllib.parse.quote(clean_text)
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=te&dt=t&q={q}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8"))
        translated = "".join(part[0] for part in res[0] if part and part[0])
        if translated.strip() and translated.strip() != clean_text:
            return translated.strip()
    except Exception as e:
        print("Google Translate error:", e, flush=True)

    # 2. Backup: MyMemory API
    try:
        q = urllib.parse.quote(clean_text)
        url = f"https://api.mymemory.translated.net/get?q={q}&langpair=en|te"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8"))
        translated = res.get("responseData", {}).get("translatedText", "")
        if translated.strip():
            return translated.strip()
    except Exception as e:
        print("MyMemory Translate error:", e, flush=True)

    return clean_text

def fetch_rss_sentiment(rss_url, fb_path):
    try:
        req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            xml_data = r.read()
        root = ET.fromstring(xml_data)
        items = root.findall(".//item")[:15]
        titles = [item.findtext("title", "").strip() for item in items if item.findtext("title")]
        if not titles:
            return

        bull, bear = 0, 0
        for t in titles:
            tl = t.lower()
            if any(w in tl for w in BULL_WORDS):
                bull += 1
            if any(w in tl for w in BEAR_WORDS):
                bear += 1

        sentiment = "BULLISH" if bull > bear else "BEARISH" if bear > bull else "NEUTRAL"
        top_headline = titles[0]
        headline_te = translate_to_telugu(top_headline)

        firebase_put(fb_path, {
            "sentiment": sentiment,
            "count": len(titles),
            "bull": bull,
            "bear": bear,
            "headline": top_headline,
            "headline_te": headline_te,
            "updated_at": int(time.time()),
        })
    except Exception as e:
        print(f"[NEWS ERROR] {fb_path}: {e}", flush=True)

# ==============================================================================
# 7. MAIN WORKER LOOP & RENDER HTTP SERVER
# ==============================================================================
def worker_loop():
    while True:
        try:
            btc = analyze_btc()
            gold = analyze_gold()
            update_paper_bot(btc, gold)
            fetch_rss_sentiment("https://cointelegraph.com/rss/tag/bitcoin", "news/latest")
            fetch_rss_sentiment("https://news.google.com/rss/search?q=gold+price+XAUUSD&hl=en-US&gl=US&ceid=US:en", "news/gold")
            print(f"[SYNC OK] BTC:${btc['close']} ({btc['signal']}) | GOLD:${gold['close']} ({gold['signal']})", flush=True)
        except Exception as e:
            print(f"[LOOP ERROR] {e}", flush=True)
        time.sleep(SCAN_INTERVAL_SEC)

class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            req_path = self.path.split("?", 1)[0]

            if req_path == "/avatar.jpg":
                img_path = os.path.join(base_dir, "avatar.jpg")
                if os.path.exists(img_path):
                    with open(img_path, "rb") as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.end_headers()
                    self.wfile.write(content)
                    return

            if req_path == "/delta-mcp.html":
                mcp_path = os.path.join(base_dir, "delta-mcp.html")
                if os.path.exists(mcp_path):
                    with open(mcp_path, "rb") as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(content)
                else:
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"delta-mcp.html not found")
                return

            html_path = os.path.join(base_dir, "index.html")
            if os.path.exists(html_path):
                with open(html_path, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(content)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"Nandu Algo Worker OK")
        except Exception as e:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(e).encode("utf-8"))

    def log_message(self, format, *args):
        return

if __name__ == "__main__":
    t = threading.Thread(target=worker_loop, daemon=True)
    t.start()
    port = int(os.environ.get("PORT", 10000))
    print(f"Starting Nandu Algo Dashboard & Worker on port {port}...", flush=True)
    server = HTTPServer(("0.0.0.0", port), DashboardHandler)
    server.serve_forever()
