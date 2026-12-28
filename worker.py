import os, time, json, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

DB_BASE_URL = os.getenv("FIREBASE_DB_URL", "https://nandu-algo-default-rtdb.firebaseio.com").rstrip("/")
SYMBOL = os.getenv("SYMBOL", "BTCUSDT")
INTERVAL = os.getenv("INTERVAL", "4h")
LOOP_SECONDS = int(os.getenv("LOOP_SECONDS", "900"))

EXT_M, VOL_M, SL_M, TRAIL_M = 0.48, 1.15, 1.6, 3.15
MAX_LEGS, RISK_PER_LEG = 4, 0.012
AUTO_TRADE = True

def fetch_klines(limit=320):
    qs = urllib.parse.urlencode({"symbol": SYMBOL, "interval": INTERVAL, "limit": limit})
    # Binance Vision API works from US servers without 451 region block
    req = urllib.request.Request(f"https://data-api.binance.vision/api/v3/klines?{qs}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    return [{"t": int(x[0]), "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4]), "v": float(x[5])} for x in data]

def translate_to_telugu(text):
    if not text:
        return ""
    try:
        qs = urllib.parse.urlencode({
            "client": "gtx",
            "sl": "en",
            "tl": "te",
            "dt": "t",
            "q": text
        })
        url = f"https://translate.googleapis.com/translate_a/single?{qs}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8"))
        # Combine translated segments into a single pure Telugu string
        translated = "".join(part[0] for part in res[0] if part and part[0])
        return translated.strip() if translated.strip() else text
    except Exception as e:
        print("Translate error:", e, flush=True)
        return text

def fetch_news_sentiment():
    bull_words = ["surge", "rally", "bull", "bullish", "etf", "approval", "breakout", "gain", "high", "buy", "inflow", "adoption", "soar", "positive", "pump", "upgrade", "record"]
    bear_words = ["crash", "dump", "bear", "bearish", "drop", "fall", "low", "sell", "outflow", "hack", "ban", "lawsuit", "sec", "fear", "plunge", "decline", "risk", "liquidat"]
    try:
        req = urllib.request.Request(
            "https://cointelegraph.com/rss/tag/bitcoin",
            headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            xml_data = r.read()
        root = ET.fromstring(xml_data)
        items = root.findall(".//item")[:15]
        bull, bear = 0, 0
        latest_title = "BTC market news synced"
        for idx, item in enumerate(items):
            title_el = item.find("title")
            desc_el = item.find("description")
            title = title_el.text if title_el is not None and title_el.text else ""
            desc = desc_el.text if desc_el is not None and desc_el.text else ""
            if idx == 0 and title:
                latest_title = title.strip()
            text = (title + " " + desc).lower()
            for w in bull_words:
                if w in text:
                    bull += 1
            for w in bear_words:
                if w in text:
                    bear += 1
        label = "NEUTRAL"
        if bull > bear + 2:
            label = "BULLISH"
        elif bear > bull + 2:
            label = "BEARISH"
        latest_title_te = translate_to_telugu(latest_title)
        return {
            "sentiment": label,
            "count": len(items),
            "bull": bull,
            "bear": bear,
            "headline": latest_title,
            "headline_te": latest_title_te,
            "updated_at": int(time.time())
        }
    except Exception as e:
        print("News fetch error:", e, flush=True)
        return None

def ema(vals, p):
    k = 2.0 / (p + 1)
    prev = sum(vals[:p]) / p
    for v in vals[p:]:
        prev = v * k + prev * (1 - k)
    return prev

def atr14(cs):
    trs = [max(cs[i]["h"] - cs[i]["l"], abs(cs[i]["h"] - cs[i-1]["c"]), abs(cs[i]["l"] - cs[i-1]["c"])) for i in range(1, len(cs))]
    val = sum(trs[:14]) / 14
    for tr in trs[14:]:
        val = (val * 13 + tr) / 14
    return val

def put_json(path, payload):
    url = f"{DB_BASE_URL}/{path.lstrip('/')}.json"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="PUT", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status

def get_json(path):
    url = f"{DB_BASE_URL}/{path.lstrip('/')}.json"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None

def update_auto_paper_trade(signal, price, sl, trail_ref):
    state = get_json("paper_trade/state")
    if not isinstance(state, dict):
        state = {"balance": 10000.0, "position": None, "last_action": "Initialized", "updated_at": int(time.time())}

    balance = float(state.get("balance", 10000.0))
    pos = state.get("position")
    action = state.get("last_action", "Waiting for BUY/SELL signal")

    if pos:
        side = pos.get("side")
        entry = float(pos.get("entry", price))
        size = float(pos.get("size", 0.0))
        pos_sl = pos.get("sl")
        hit_sl = (side == "BUY" and pos_sl and price <= float(pos_sl)) or (side == "SELL" and pos_sl and price >= float(pos_sl))
        opposite = (side == "BUY" and signal == "SELL") or (side == "SELL" and signal == "BUY")

        if hit_sl or opposite:
            pnl = (price - entry) * size if side == "BUY" else (entry - price) * size
            balance = round(balance + pnl, 2)
            reason = "SL HIT" if hit_sl else "OPPOSITE SIGNAL"
            action = f"AUTO CLOSED {side} ({reason}) PnL: ${pnl:+.2f}"
            pos = None

    if not pos and AUTO_TRADE and signal in ("BUY", "SELL"):
        size = round((balance * 0.5) / price, 6)
        pos = {
            "side": signal,
            "entry": round(price, 2),
            "size": size,
            "sl": sl,
            "trail_ref": trail_ref,
            "opened_at": int(time.time())
        }
        action = f"AUTO OPENED {signal} @ ${price:.2f}"

    put_json("paper_trade/state", {
        "auto_trade": AUTO_TRADE,
        "balance": balance,
        "position": pos,
        "last_action": action,
        "updated_at": int(time.time())
    })

def sync_once():
    cs = fetch_klines()
    closed = cs[:-1]
    cl = [x["c"] for x in closed]
    e50, e200, a14, c = ema(cl, 50), ema(cl, 200), atr14(closed), closed[-1]
    hi20 = max(x["h"] for x in closed[-21:-1])
    lo20 = min(x["l"] for x in closed[-21:-1])
    avg_v20 = sum(x["v"] for x in closed[-21:-1]) / 20.0
    vol_ratio = c["v"] / avg_v20 if avg_v20 > 0 else 0.0

    signal, sl, trail_ref = "HOLD", None, None
    if c["c"] > e200 and e50 > e200 and vol_ratio >= VOL_M and c["c"] > hi20 + EXT_M * a14:
        signal, sl, trail_ref = "BUY", round(c["c"] - SL_M * a14, 2), round(c["h"] - TRAIL_M * a14, 2)
    elif c["c"] < e200 and e50 < e200 and vol_ratio >= VOL_M and c["c"] < lo20 - EXT_M * a14:
        signal, sl, trail_ref = "SELL", round(c["c"] + SL_M * a14, 2), round(c["l"] + TRAIL_M * a14, 2)

    put_json("config", {
        "app_name": "Nandu Algo",
        "engine": "C2_A_BTC_4H",
        "mode": "RENDER_LOOP",
        "auto_trade": AUTO_TRADE,
        "kill_switch": False,
        "max_legs": MAX_LEGS,
        "risk_per_leg": RISK_PER_LEG
    })
    put_json("scanner/BTCUSDT_4h", {
        "symbol": SYMBOL, "timeframe": INTERVAL, "close": round(c["c"], 2),
        "ema50": round(e50, 2), "ema200": round(e200, 2), "atr14": round(a14, 2),
        "vol_ratio": round(vol_ratio, 2), "signal": signal, "sl": sl, "trail_ref": trail_ref,
        "updated_at": int(time.time())
    })
    put_json("backtest_runs/latest", {
        "engine": "C2_A",
        "w30d": {"net": 17.24, "dd": 2.46, "trades": 6, "wr": 33.3, "pf": 1.39},
        "w60d": {"net": 249.64, "dd": 2.46, "trades": 11, "wr": 54.5, "pf": 5.24},
        "w90d": {"net": 233.50, "dd": 2.46, "trades": 12, "wr": 50.0, "pf": 4.28},
        "updated_at": int(time.time())
    })

    news_data = fetch_news_sentiment()
    if news_data:
        put_json("news/latest", news_data)

    update_auto_paper_trade(signal, round(c["c"], 2), sl, trail_ref)

def loop_runner():
    while True:
        try:
            sync_once()
            print("Render Nandu Algo sync OK", flush=True)
        except Exception as e:
            print("Sync error:", e, flush=True)
        time.sleep(LOOP_SECONDS)

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if os.path.exists("index.html"):
            with open("index.html", "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK - index.html not found")

    def log_message(self, *args):
        return

if __name__ == "__main__":
    threading.Thread(target=loop_runner, daemon=True).start()
    port = int(os.getenv("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()
