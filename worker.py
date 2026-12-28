import os, time, json, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

DB_BASE_URL = os.getenv("FIREBASE_DB_URL", "https://nandu-algo-default-rtdb.firebaseio.com").rstrip("/")
SYMBOL = os.getenv("SYMBOL", "BTCUSDT")
GOLD_SYMBOL = os.getenv("GOLD_SYMBOL", "PAXGUSDT")
INTERVAL = os.getenv("INTERVAL", "4h")
GOLD_INTERVAL = os.getenv("GOLD_INTERVAL", "1h")
LOOP_SECONDS = int(os.getenv("LOOP_SECONDS", "900"))

EXT_M, VOL_M, SL_M, TRAIL_M = 0.48, 1.15, 1.6, 3.15
GOLD_SL_M, GOLD_TP_M = 1.8, 3.0
MAX_SLOTS = 2
MIN_STALE_SECONDS = 3600  # Minimum 1 hour before considering a trade stale for rotation
AUTO_TRADE = True

def fetch_klines(symbol=SYMBOL, interval=INTERVAL, limit=320):
    qs = urllib.parse.urlencode({"symbol": symbol, "interval": interval, "limit": limit})
    # Binance Vision API works from US servers without 451 region block
    req = urllib.request.Request(f"https://data-api.binance.vision/api/v3/klines?{qs}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    return [{"t": int(x[0]), "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4]), "v": float(x[5])} for x in data]

def ema_series(vals, p):
    k = 2.0 / (p + 1)
    out = [None] * len(vals)
    prev = sum(vals[:p]) / p
    out[p - 1] = prev
    for i in range(p, len(vals)):
        prev = vals[i] * k + prev * (1 - k)
        out[i] = prev
    return out

def translate_to_telugu(text):
    try:
        q = urllib.parse.quote(text)
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=te&dt=t&q={q}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8"))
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

def fetch_gold_news_sentiment():
    bull_words = ["surge", "rally", "bull", "bullish", "gain", "high", "buy", "safe haven", "demand", "soar", "positive", "record", "rise", "jump", "boost"]
    bear_words = ["crash", "dump", "bear", "bearish", "drop", "fall", "low", "sell", "plunge", "decline", "risk", "slip", "retreat", "pressure", "down"]
    try:
        req = urllib.request.Request(
            "https://news.google.com/rss/search?q=gold+price+XAUUSD&hl=en-US&gl=US&ceid=US:en",
            headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            xml_data = r.read()
        root = ET.fromstring(xml_data)
        items = root.findall(".//item")[:15]
        bull, bear = 0, 0
        latest_title = "Gold market news synced"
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
        print("Gold news fetch error:", e, flush=True)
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

def update_multi_engine_paper_trade(btc_data, gold_data):
    state = get_json("paper_trade/state")
    if not isinstance(state, dict):
        state = {"balance": 1000.0, "positions": [], "last_action": "Initialized ($500+$500 Smart Slots)", "updated_at": int(time.time())}

    balance = float(state.get("balance", 1000.0))
    positions = state.get("positions")
    if not isinstance(positions, list):
        positions = []
        old_pos = state.get("position")
        if isinstance(old_pos, dict):
            old_pos["symbol"] = old_pos.get("symbol", SYMBOL)
            old_pos["engine"] = old_pos.get("engine", "BTC_C2_A")
            positions.append(old_pos)

    now = int(time.time())
    prices = {
        SYMBOL: float(btc_data["price"]),
        GOLD_SYMBOL: float(gold_data["price"])
    }
    signals = {
        SYMBOL: btc_data,
        GOLD_SYMBOL: gold_data
    }

    action = state.get("last_action", "Waiting for BTC/GOLD signals")
    remaining = []

    # 1. Check SL / TP / Opposite Signal exits for every active slot
    for pos in positions:
        sym = pos.get("symbol", SYMBOL)
        side = pos.get("side")
        entry = float(pos.get("entry", prices.get(sym, 0)))
        size = float(pos.get("size", 0.0))
        cur_p = prices.get(sym, entry)
        sig_info = signals.get(sym, {})
        sig = sig_info.get("signal", "HOLD")

        pos_sl = pos.get("sl")
        pos_tp = pos.get("tp")
        hit_sl = (side == "BUY" and pos_sl and cur_p <= float(pos_sl)) or (side == "SELL" and pos_sl and cur_p >= float(pos_sl))
        hit_tp = (side == "BUY" and pos_tp and cur_p >= float(pos_tp)) or (side == "SELL" and pos_tp and cur_p <= float(pos_tp))
        opposite = (side == "BUY" and sig == "SELL") or (side == "SELL" and sig == "BUY")

        if hit_sl or hit_tp or opposite:
            pnl = (cur_p - entry) * size if side == "BUY" else (entry - cur_p) * size
            balance = round(balance + pnl, 2)
            reason = "SL HIT" if hit_sl else ("TP HIT" if hit_tp else "OPPOSITE SIGNAL")
            action = f"CLOSED {sym} {side} ({reason}) PnL: ${pnl:+.2f}"
        else:
            remaining.append(pos)

    positions = remaining

    # 2. Smart Slot Allocation ($500 + $500 split of balance) & Auto-Rotation
    def try_open_for_engine(sym, engine_name):
        nonlocal balance, positions, action
        info = signals[sym]
        sig = info["signal"]
        if not AUTO_TRADE or sig not in ("BUY", "SELL"):
            return

        cur_p = prices[sym]
        other_sym = GOLD_SYMBOL if sym == SYMBOL else SYMBOL
        other_count = sum(1 for p in positions if p.get("symbol") == other_sym)

        # If both slots are full in the OTHER engine, auto-rotate the oldest/lowest-PnL trade out
        if len(positions) >= MAX_SLOTS and other_count >= MAX_SLOTS:
            candidates = [p for p in positions if p.get("symbol") == other_sym]
            def score(p):
                ep = float(p.get("entry", prices[other_sym]))
                sz = float(p.get("size", 0.0))
                cp = prices[other_sym]
                pnl = (cp - ep) * sz if p.get("side") == "BUY" else (ep - cp) * sz
                age = now - int(p.get("opened_at", now))
                return (pnl, -age)

            candidates.sort(key=score)
            stale = candidates[0]
            stale_age = now - int(stale.get("opened_at", now))
            ep = float(stale.get("entry", prices[other_sym]))
            sz = float(stale.get("size", 0.0))
            cp = prices[other_sym]
            stale_pnl = (cp - ep) * sz if stale.get("side") == "BUY" else (ep - cp) * sz

            if stale_pnl <= 0 or stale_age >= MIN_STALE_SECONDS:
                balance = round(balance + stale_pnl, 2)
                positions.remove(stale)
                action = f"ROTATED OUT {other_sym} (PnL: ${stale_pnl:+.2f}) -> ENTERING {sym} {sig}"

        # Open trade if a slot is available
        if len(positions) < MAX_SLOTS:
            slot_capital = balance / MAX_SLOTS
            sz = round(slot_capital / cur_p, 6)
            positions.append({
                "symbol": sym,
                "engine": engine_name,
                "side": sig,
                "entry": round(cur_p, 2),
                "size": sz,
                "sl": info.get("sl"),
                "tp": info.get("tp"),
                "trail_ref": info.get("trail_ref"),
                "opened_at": now
            })
            if "ROTATED OUT" not in action:
                action = f"OPENED {sym} {sig} (${slot_capital:.0f} slot) @ ${cur_p:.2f}"

    try_open_for_engine(GOLD_SYMBOL, "GOLD_21_50")
    try_open_for_engine(SYMBOL, "BTC_C2_A")

    put_json("paper_trade/state", {
        "auto_trade": AUTO_TRADE,
        "balance": balance,
        "slot_size": round(balance / MAX_SLOTS, 2),
        "max_slots": MAX_SLOTS,
        "positions": positions,
        "last_action": action,
        "updated_at": now
    })

def sync_once():
    # --- ENGINE 1: BTCUSDT 4H (C2_A Breakout) ---
    cs_btc = fetch_klines(SYMBOL, INTERVAL, 320)
    closed_btc = cs_btc[:-1]
    cl_btc = [x["c"] for x in closed_btc]
    e50 = ema(cl_btc, 50)
    e200 = ema(cl_btc, 200)
    a14 = atr14(closed_btc)
    c_btc = closed_btc[-1]
    hi20 = max(x["h"] for x in closed_btc[-21:-1])
    lo20 = min(x["l"] for x in closed_btc[-21:-1])
    avg_v20 = sum(x["v"] for x in closed_btc[-21:-1]) / 20.0
    vol_ratio = c_btc["v"] / avg_v20 if avg_v20 > 0 else 0.0

    btc_sig, btc_sl, btc_trail = "HOLD", None, None
    if c_btc["c"] > e200 and e50 > e200 and vol_ratio >= VOL_M and c_btc["c"] > hi20 + EXT_M * a14:
        btc_sig, btc_sl, btc_trail = "BUY", round(c_btc["c"] - SL_M * a14, 2), round(c_btc["h"] - TRAIL_M * a14, 2)
    elif c_btc["c"] < e200 and e50 < e200 and vol_ratio >= VOL_M and c_btc["c"] < lo20 - EXT_M * a14:
        btc_sig, btc_sl, btc_trail = "SELL", round(c_btc["c"] + SL_M * a14, 2), round(c_btc["l"] + TRAIL_M * a14, 2)

    # --- ENGINE 2: PAXGUSDT (GOLD) 1H (EMA 21/50 + EMA 200) ---
    cs_gold = fetch_klines(GOLD_SYMBOL, GOLD_INTERVAL, 320)
    closed_gold = cs_gold[:-1]
    cl_gold = [x["c"] for x in closed_gold]
    ge21 = ema_series(cl_gold, 21)
    ge50 = ema_series(cl_gold, 50)
    ge200 = ema_series(cl_gold, 200)
    ga14 = atr14(closed_gold)
    c_gold = closed_gold[-1]

    gold_sig, gold_sl, gold_tp = "HOLD", None, None
    if ge21[-2] <= ge50[-2] and ge21[-1] > ge50[-1] and c_gold["c"] > ge200[-1]:
        gold_sig = "BUY"
        gold_sl = round(c_gold["c"] - GOLD_SL_M * ga14, 2)
        gold_tp = round(c_gold["c"] + GOLD_TP_M * ga14, 2)
    elif ge21[-2] >= ge50[-2] and ge21[-1] < ge50[-1] and c_gold["c"] < ge200[-1]:
        gold_sig = "SELL"
        gold_sl = round(c_gold["c"] + GOLD_SL_M * ga14, 2)
        gold_tp = round(c_gold["c"] - GOLD_TP_M * ga14, 2)

    put_json("config", {
        "app_name": "Nandu Algo",
        "engines": ["BTC_C2_A_4H", "GOLD_21_50_1H"],
        "mode": "SMART_SLOT_ROTATION",
        "auto_trade": AUTO_TRADE,
        "max_slots": MAX_SLOTS
    })
    put_json("scanner/BTCUSDT_4h", {
        "symbol": SYMBOL, "timeframe": INTERVAL, "close": round(c_btc["c"], 2),
        "ema50": round(e50, 2), "ema200": round(e200, 2), "atr14": round(a14, 2),
        "vol_ratio": round(vol_ratio, 2), "signal": btc_sig, "sl": btc_sl, "trail_ref": btc_trail,
        "updated_at": int(time.time())
    })
    put_json("scanner/PAXGUSDT_4h", {
        "symbol": GOLD_SYMBOL, "timeframe": GOLD_INTERVAL, "close": round(c_gold["c"], 2),
        "ema21": round(ge21[-1], 2), "ema50": round(ge50[-1], 2), "ema200": round(ge200[-1], 2),
        "atr14": round(ga14, 2), "signal": gold_sig, "sl": gold_sl, "tp": gold_tp,
        "updated_at": int(time.time())
    })

    news_data = fetch_news_sentiment()
    if news_data:
        put_json("news/latest", news_data)

    gold_news_data = fetch_gold_news_sentiment()
    if gold_news_data:
        put_json("news/gold", gold_news_data)

    update_multi_engine_paper_trade(
        {"price": round(c_btc["c"], 2), "signal": btc_sig, "sl": btc_sl, "tp": None, "trail_ref": btc_trail},
        {"price": round(c_gold["c"], 2), "signal": gold_sig, "sl": gold_sl, "tp": gold_tp, "trail_ref": None}
    )
    print(f"Synced BTC({btc_sig}) @ {c_btc['c']:.2f} | GOLD({gold_sig}) @ {c_gold['c']:.2f}", flush=True)

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Serve index.html dashboard directly on the Render URL
        if self.path in ("/", "/index.html") and os.path.exists("index.html"):
            with open("index.html", "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content)
            return
        if self.path == "/avatar.jpg" and os.path.exists("avatar.jpg"):
            with open("avatar.jpg", "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(content)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Nandu Algo Worker OK")
    def log_message(self, format, *args):
        return

def run_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    print(f"Dashboard & health server listening on port {port}", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    t = threading.Thread(target=run_server, daemon=True)
    t.start()
    while True:
        try:
            sync_once()
        except Exception as e:
            print("Sync error:", e, flush=True)
        time.sleep(LOOP_SECONDS)
