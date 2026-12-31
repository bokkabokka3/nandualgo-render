import hashlib
import hmac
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
FIREBASE_BASE = os.getenv("FIREBASE_BASE", "https://nandu-algo-default-rtdb.firebaseio.com").rstrip("/")
BINANCE_BASE = os.getenv("BINANCE_BASE", "https://data-api.binance.vision/api/v3/klines")

COINDCX_API_KEY = os.getenv("COINDCX_API_KEY", "").strip()
COINDCX_API_SECRET = os.getenv("COINDCX_API_SECRET", "").strip()
COINDCX_BASE_URL = os.getenv("COINDCX_BASE_URL", "https://api.coindcx.com").rstrip("/")
COINDCX_PROXY_URL = os.getenv("COINDCX_PROXY_URL", "").strip()
LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() in ("1", "true", "yes")

# Engine toggles: ONLY BTC 4H Shield (Swing/Positional) is active for trading
ENABLE_BTC_4H_TRADING = True
ENABLE_GOLD_TRADING = False
ENABLE_INTRA_TRADING = False

BTC_SYMBOL = "BTCUSDT"
BTC_INTERVAL = "4h"
BTC_15M_INTERVAL = "15m"
GOLD_SYMBOL = "PAXGUSDT"
GOLD_INTERVAL = "1h"

SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "60"))
NEWS_INTERVAL_SEC = int(os.getenv("NEWS_INTERVAL_SEC", "1800"))
ENABLE_NEWS_TRANSLATE = os.getenv("ENABLE_NEWS_TRANSLATE", "true").lower() in ("1", "true", "yes")

MAX_SLOTS = 2
BOT_BUDGET_USD = float(os.getenv("BOT_BUDGET_USD", "500.0"))
SLOT_BUDGET_USD = BOT_BUDGET_USD / MAX_SLOTS
LEVERAGE = float(os.getenv("LEVERAGE", "3.0"))
MAX_RISK_PCT = float(os.getenv("MAX_RISK_PCT", "5.0"))
FEE_RATE = float(os.getenv("FEE_RATE", "0.0006"))

# Shield rules (BTC 4H Shield)
SL_ATR_MULT = float(os.getenv("SL_ATR_MULT", "1.6"))
TRAIL_ATR_MULT = float(os.getenv("TRAIL_ATR_MULT", "3.5"))
BODY_MIN_RATIO = float(os.getenv("BODY_MIN_RATIO", "0.60"))
VOL_MIN_MULT = float(os.getenv("VOL_MIN_MULT", "1.5"))
ADX_MIN_VAL = float(os.getenv("ADX_MIN_VAL", "22.0"))

MAX_CONSECUTIVE_LOSSES = int(os.getenv("MAX_CONSECUTIVE_LOSSES", "3"))
PAUSE_SECONDS = int(os.getenv("PAUSE_SECONDS", "43200"))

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

_TRANSLATE_CACHE = {}
_TRANSLATE_COOLDOWN_UNTIL = {"google": 0, "mymemory": 0}
_LAST_NEWS_TS = 0

# ==============================================================================
# 2. HTTP, FIREBASE & COINDCX FUTURES API HELPERS
# ==============================================================================
def fetch_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "NanduAlgoRender/5.0"})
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
            headers={"Content-Type": "application/json", "User-Agent": "NanduAlgoRender/5.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except Exception as e:
        print(f"[FB PUT ERROR] {path}: {e}", flush=True)
        return None

def firebase_post(path, data):
    try:
        body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            f"{FIREBASE_BASE}/{path}.json",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "NanduAlgoRender/5.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except Exception as e:
        print(f"[FB POST ERROR] {path}: {e}", flush=True)
        return None

def log_trade_history(pos, exit_px, pnl, reason, is_live=False):
    now = int(time.time())
    date_str = time.strftime("%Y-%m-%d", time.gmtime(now + 19800))
    record = {
        "symbol": pos.get("symbol", BTC_SYMBOL),
        "engine": pos.get("engine", "BTC_4H_SHIELD"),
        "side": pos.get("side", "BUY"),
        "entry": round(float(pos.get("entry", 0.0)), 2),
        "exit": round(float(exit_px), 2),
        "pnl": round(float(pnl), 2),
        "reason": reason,
        "date": date_str,
        "year": date_str[:4],
        "month": date_str[:7],
        "mode": "LIVE" if is_live else "PRACTICE",
        "closed_at": now,
    }
    path = "live_trade/history" if is_live else "paper_trade/history"
    firebase_post(path, record)

def _coindcx_sign(json_body_str):
    return hmac.new(
        COINDCX_API_SECRET.encode("utf-8"),
        json_body_str.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

def get_effective_live_mode():
    fb_live = firebase_get("config/live_trading")
    return bool(fb_live) if fb_live is not None else LIVE_TRADING

def place_coindcx_order(symbol, side, size_usd, entry_price, reduce_only=False):
    pair = "B-PAXG_USDT" if "PAXG" in symbol else "B-BTC_USDT"
    qty = round(max(0.001, size_usd / max(1.0, entry_price)), 3)

    is_live = get_effective_live_mode()
    if not is_live:
        print(f"[COINDCX DRY] {side.upper()} {pair} qty={qty} (~${size_usd:.2f} @ ${entry_price:.2f}, reduce_only={reduce_only})", flush=True)
        return None
    if not COINDCX_API_KEY or not COINDCX_API_SECRET:
        print("[COINDCX ERROR] Missing COINDCX_API_KEY or COINDCX_API_SECRET!", flush=True)
        return None

    payload = {
        "timestamp": int(round(time.time() * 1000)),
        "order": {
            "side": side.lower(),
            "pair": pair,
            "order_type": "market_order",
            "total_quantity": qty,
            "leverage": int(LEVERAGE),
            "notification": "no_notification",
            "time_in_force": "immediate_or_cancel",
            "hidden": False,
            "post_only": False,
        }
    }
    json_body = json.dumps(payload, separators=(",", ":"))
    sig = _coindcx_sign(json_body)
    headers = {
        "Content-Type": "application/json",
        "X-AUTH-APIKEY": COINDCX_API_KEY,
        "X-AUTH-SIGNATURE": sig,
        "User-Agent": "NanduAlgoRender/5.0",
    }

    url = f"{COINDCX_BASE_URL}/exchange/v1/derivatives/futures/orders/create"
    req = urllib.request.Request(url, data=json_body.encode("utf-8"), method="POST", headers=headers)

    try:
        if COINDCX_PROXY_URL:
            proxy_handler = urllib.request.ProxyHandler({"http": COINDCX_PROXY_URL, "https": COINDCX_PROXY_URL})
            opener = urllib.request.build_opener(proxy_handler)
            resp = opener.open(req, timeout=20)
        else:
            resp = urllib.request.urlopen(req, timeout=20)
        with resp:
            out = json.loads(resp.read().decode("utf-8"))
            print(f"[COINDCX ORDER OK] {side.upper()} {pair} qty={qty}: {out}", flush=True)
            return out
    except Exception as e:
        print(f"[COINDCX ORDER ERROR] {pair} {side}: {e}", flush=True)
        return None

# ==============================================================================
# 3. TECHNICAL INDICATORS
# ==============================================================================
def fetch_klines(symbol, interval, limit=600):
    url = f"{BINANCE_BASE}?symbol={symbol}&interval={interval}&limit={limit}"
    raw = fetch_json(url, timeout=20)
    return [
        {"t": int(x[0]), "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4]), "v": float(x[5])}
        for x in raw
    ]

def ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1.0)
    out[period - 1] = sum(values[:period]) / period
    for i in range(period, len(values)):
        out[i] = values[i] * k + out[i - 1] * (1.0 - k)
    return out

def sma_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    s = sum(values[:period])
    out[period - 1] = s / period
    for i in range(period, len(values)):
        s += values[i] - values[i - period]
        out[i] = s / period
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

def adx_series(candles, period=14):
    n = len(candles)
    adx = [None] * n
    tr = [0.0] * n
    dp = [0.0] * n
    dm = [0.0] * n
    for i in range(1, n):
        up = candles[i]["h"] - candles[i - 1]["h"]
        dn = candles[i - 1]["l"] - candles[i]["l"]
        dp[i] = up if (up > dn and up > 0) else 0.0
        dm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(
            candles[i]["h"] - candles[i]["l"],
            abs(candles[i]["h"] - candles[i - 1]["c"]),
            abs(candles[i]["l"] - candles[i - 1]["c"]),
        )
    ts = sum(tr[1 : period + 1])
    ps = sum(dp[1 : period + 1])
    ms = sum(dm[1 : period + 1])
    dx = [0.0] * n
    for i in range(period, n):
        if i > period:
            ts = ts - (ts / period) + tr[i]
            ps = ps - (ps / period) + dp[i]
            ms = ms - (ms / period) + dm[i]
        pdi = 100.0 * (ps / ts) if ts > 0 else 0.0
        mdi = 100.0 * (ms / ts) if ts > 0 else 0.0
        dx[i] = (100.0 * abs(pdi - mdi) / (pdi + mdi)) if (pdi + mdi) > 0 else 0.0
    st = period * 2
    if st < n:
        v = sum(dx[period:st]) / period
        adx[st - 1] = v
        for i in range(st, n):
            v = ((v * (period - 1)) + dx[i]) / period
            adx[i] = v
    return adx

# ==============================================================================
# 4. ENGINE 1 (ACTIVE: BTC 4H SHIELD), ENGINE 2 & 3 (DISPLAY ONLY)
# ==============================================================================
def analyze_btc():
    cs = fetch_klines(BTC_SYMBOL, BTC_INTERVAL, limit=600)
    closes = [x["c"] for x in cs]
    vols = [x["v"] for x in cs]

    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    vma20 = sma_series(vols, 20)
    atrs = atr_series(cs, 14)
    adxs = adx_series(cs, 14)

    lb = 20
    i = len(cs) - 2
    c = cs[i]
    prev_c = cs[i - 1]
    atr_val = atrs[i] or 0.0
    adx_val = adxs[i]
    ema50_val = e50[i]
    ema200_val = e200[i]
    vol_ratio = (c["v"] / vma20[i]) if (vma20[i] and vma20[i] > 0) else 0.0
    rng_candle = max(1e-9, c["h"] - c["l"])
    body_ratio = abs(c["c"] - c["o"]) / rng_candle

    prev_hi = max(x["h"] for x in cs[i - lb : i])
    prev_lo = min(x["l"] for x in cs[i - lb : i])

    signal = "HOLD"
    if ema50_val is not None and ema200_val is not None and atr_val > 0:
        raw_sig = None
        # Trend Filter: EMA 50 & EMA 200 alignment
        if c["c"] > prev_hi and prev_c["c"] <= prev_hi and c["c"] > ema50_val > ema200_val:
            raw_sig = "BUY"
        elif c["c"] < prev_lo and prev_c["c"] >= prev_lo and c["c"] < ema50_val < ema200_val:
            raw_sig = "SELL"

        if raw_sig is not None:
            body_ok = body_ratio >= BODY_MIN_RATIO
            vol_ok = vma20[i] is not None and c["v"] >= VOL_MIN_MULT * vma20[i]
            adx_ok = adx_val is not None and adx_val >= ADX_MIN_VAL
            if body_ok and vol_ok and adx_ok:
                signal = raw_sig

    entry_px = cs[-1]["c"]
    risk_dist = SL_ATR_MULT * atr_val
    trail_dist = TRAIL_ATR_MULT * atr_val
    sl = round(entry_px - risk_dist, 2) if signal == "BUY" else (round(entry_px + risk_dist, 2) if signal == "SELL" else None)
    trail_sl = round(entry_px - trail_dist, 2) if signal == "BUY" else (round(entry_px + trail_dist, 2) if signal == "SELL" else None)

    payload = {
        "symbol": BTC_SYMBOL,
        "interval": BTC_INTERVAL,
        "engine": "BTC_4H_SHIELD",
        "close": round(entry_px, 2),
        "ema50": round(ema50_val or 0.0, 2),
        "ema200": round(ema200_val or 0.0, 2),
        "atr14": round(atr_val, 2),
        "adx14": round(adx_val or 0.0, 2),
        "vol_ratio": round(vol_ratio, 2),
        "body_ratio": round(body_ratio, 2),
        "signal": signal,
        "sl": sl,
        "trail_sl": trail_sl,
        "trail_atr_mult": TRAIL_ATR_MULT,
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/BTCUSDT_4h", payload)
    return payload

def analyze_gold():
    cs = fetch_klines(GOLD_SYMBOL, GOLD_INTERVAL, limit=250)
    closes = [x["c"] for x in cs]
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    atrs = atr_series(cs, 14)
    i = len(cs) - 2
    payload = {
        "symbol": GOLD_SYMBOL,
        "interval": GOLD_INTERVAL,
        "engine": "GOLD_EMA_1H",
        "close": round(cs[-1]["c"], 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atrs[i] or 0.0, 2),
        "signal": "HOLD",
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/PAXGUSDT_1h", payload)
    return payload

def analyze_btc_15m():
    cs = fetch_klines(BTC_SYMBOL, BTC_15M_INTERVAL, limit=250)
    closes = [x["c"] for x in cs]
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    atrs = atr_series(cs, 14)
    i = len(cs) - 2
    payload = {
        "symbol": "BTCUSDT_15M",
        "interval": BTC_15M_INTERVAL,
        "engine": "BTC_15M_E200",
        "close": round(cs[-1]["c"], 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atrs[i] or 0.0, 2),
        "signal": "HOLD",
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/BTCUSDT_15m", payload)
    return payload

# ==============================================================================
# 5. TRADING ENGINE (CLEAN 1-STRATEGY EXECUTION + TRAILING SL)
# ==============================================================================
def _calc_pnl_net(pos, exit_price):
    gross = (exit_price - pos["entry"]) * pos["size"] if pos["side"] == "BUY" else (pos["entry"] - exit_price) * pos["size"]
    fees = (pos["entry"] + exit_price) * FEE_RATE * pos["size"]
    return gross - fees

def update_bot(btc, gold):
    now = int(time.time())
    is_live = get_effective_live_mode()
    state_path = "live_trade/state" if is_live else "paper_trade/state"
    default_budget = 0.0 if is_live else BOT_BUDGET_USD

    state = firebase_get(state_path) or {}
    balance = float(state.get("balance", default_budget))
    positions = state.get("positions", [])
    if not isinstance(positions, list):
        positions = []
    streak_losses = int(state.get("consecutive_losses", 0))
    paused_until = int(state.get("paused_until", 0))
    last_action = state.get("last_action", "Initialized")

    prices = {BTC_SYMBOL: btc["close"], GOLD_SYMBOL: gold["close"]}
    atr_now = float(btc.get("atr14") or 0.0)
    remaining = []

    for p in positions:
        sym = p.get("symbol", BTC_SYMBOL)
        cur = float(prices.get(sym, p["entry"]))
        side = p["side"]
        sl = p.get("sl")
        trail_sl = p.get("trail_sl")

        # Update trailing stop loss using 3.5x ATR
        if atr_now > 0:
            trail_dist = TRAIL_ATR_MULT * atr_now
            if side == "BUY":
                candidate = round(cur - trail_dist, 2)
                trail_sl = max(trail_sl, candidate) if trail_sl is not None else candidate
            else:
                candidate = round(cur + trail_dist, 2)
                trail_sl = min(trail_sl, candidate) if trail_sl is not None else candidate
            p["trail_sl"] = trail_sl

        hit_sl = (side == "BUY" and sl and cur <= sl) or (side == "SELL" and sl and cur >= sl)
        hit_trail = (side == "BUY" and trail_sl and cur <= trail_sl) or (side == "SELL" and trail_sl and cur >= trail_sl)

        risk_base = BOT_BUDGET_USD if not is_live else max(balance, 0.0)
        max_loss_usd = -(risk_base * (MAX_RISK_PCT / 100.0)) if risk_base > 0 else -1e9
        live_net_pnl = _calc_pnl_net(p, cur)
        hit_max_loss = (risk_base > 0) and (live_net_pnl <= max_loss_usd)

        if hit_sl or hit_trail or hit_max_loss:
            exit_px = float(cur if hit_max_loss else (trail_sl if hit_trail else sl))
            pnl = _calc_pnl_net(p, exit_px)
            balance += pnl
            close_side = "SELL" if side == "BUY" else "BUY"
            place_coindcx_order(sym, close_side, float(p.get("notional_usd", 0.0)), exit_px, reduce_only=True)
            reason = f"{MAX_RISK_PCT:.0f}% Hard SL" if hit_max_loss else ("Trail SL Hit" if hit_trail else "SL Hit")
            log_trade_history(p, exit_px, pnl, reason, is_live=is_live)

            if pnl < 0:
                streak_losses += 1
                if streak_losses >= MAX_CONSECUTIVE_LOSSES:
                    paused_until = now + PAUSE_SECONDS
            else:
                streak_losses = 0
            last_action = f"{sym} {side} {reason} ({pnl:+.2f})"
        else:
            remaining.append(p)

    positions = remaining

    if now >= paused_until and ENABLE_BTC_4H_TRADING and (not is_live or balance > 0):
        sig = btc.get("signal", "HOLD")
        if sig in ("BUY", "SELL") and not any(p.get("symbol") == BTC_SYMBOL for p in positions) and len(positions) < MAX_SLOTS:
            entry = float(btc["close"])
            budget_ref = BOT_BUDGET_USD if not is_live else balance
            margin_usd = min(budget_ref / MAX_SLOTS, max(0.0, balance / MAX_SLOTS))
            notional_usd = margin_usd * LEVERAGE
            size = notional_usd / entry if entry > 0 and notional_usd > 0 else 0.0
            if size > 0:
                positions.append({
                    "symbol": BTC_SYMBOL,
                    "engine": "BTC_4H_SHIELD",
                    "side": sig,
                    "leverage": LEVERAGE,
                    "entry": entry,
                    "size": size,
                    "margin_usd": round(margin_usd, 2),
                    "notional_usd": round(notional_usd, 2),
                    "sl": btc["sl"],
                    "trail_sl": btc["trail_sl"],
                    "opened_at": now,
                })
                place_coindcx_order(BTC_SYMBOL, sig, notional_usd, entry, reduce_only=False)
                last_action = f"OPEN {BTC_SYMBOL} {sig} @ ${entry:.2f} ({LEVERAGE:.0f}x)"

    firebase_put(state_path, {
        "budget_usd": default_budget,
        "leverage": LEVERAGE,
        "balance": round(balance, 2),
        "positions": positions,
        "consecutive_losses": streak_losses,
        "paused_until": paused_until,
        "dry_run": not is_live,
        "live_trading": is_live,
        "broker": "CoinDCX",
        "last_action": last_action,
        "updated_at": now,
    })
    return is_live

# ==============================================================================
# 6. TELUGU LIVE NEWS SENTIMENT
# ==============================================================================
def translate_to_telugu(text):
    if not text:
        return ""
    clean_text = text.split(" - ")[0].strip() if " - " in text else text.strip()
    if not ENABLE_NEWS_TRANSLATE:
        return clean_text
    if clean_text in _TRANSLATE_CACHE:
        return _TRANSLATE_CACHE[clean_text]
    now = int(time.time())
    if now >= _TRANSLATE_COOLDOWN_UNTIL["google"]:
        try:
            q = urllib.parse.quote(clean_text)
            url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=te&dt=t&q={q}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                res = json.loads(r.read().decode("utf-8"))
            translated = "".join(part[0] for part in res[0] if part and part[0]).strip()
            if translated and translated != clean_text:
                _TRANSLATE_CACHE[clean_text] = translated
                return translated
        except Exception as e:
            if "429" in str(e):
                _TRANSLATE_COOLDOWN_UNTIL["google"] = now + 1800
    return clean_text

def fetch_rss_sentiment(rss_url, fb_path):
    try:
        req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            xml_data = r.read()
        root = ET.fromstring(xml_data)
        items = root.findall(".//item")[:10]
        titles = [item.findtext("title", "").strip() for item in items if item.findtext("title")]
        if not titles:
            return
        bull = sum(1 for t in titles if any(w in t.lower() for w in BULL_WORDS))
        bear = sum(1 for t in titles if any(w in t.lower() for w in BEAR_WORDS))
        sentiment = "BULLISH" if bull > bear else "BEARISH" if bear > bull else "NEUTRAL"
        top_headline = titles[0]
        firebase_put(fb_path, {
            "sentiment": sentiment,
            "headline": top_headline,
            "headline_te": translate_to_telugu(top_headline),
            "updated_at": int(time.time()),
        })
    except Exception as e:
        print(f"[NEWS ERROR] {fb_path}: {e}", flush=True)

# ==============================================================================
# 7. MAIN WORKER LOOP & RENDER HTTP SERVER
# ==============================================================================
def worker_loop():
    global _LAST_NEWS_TS
    while True:
        try:
            btc = analyze_btc()
            gold = analyze_gold()
            analyze_btc_15m()
            is_live = update_bot(btc, gold)

            now = time.time()
            if now - _LAST_NEWS_TS >= NEWS_INTERVAL_SEC:
                fetch_rss_sentiment("https://cointelegraph.com/rss/tag/bitcoin", "news/latest")
                _LAST_NEWS_TS = now

            print(
                f"[SYNC OK] BTC4H:${btc['close']} ({btc['signal']}) | "
                f"ADX:{btc['adx14']} VOL:{btc['vol_ratio']}x BODY:{btc['body_ratio']*100:.0f}% | "
                f"LEV={LEVERAGE}x | LIVE={is_live}",
                flush=True
            )
        except Exception as e:
            print(f"[LOOP ERROR] {e}", flush=True)
        time.sleep(SCAN_INTERVAL_SEC)

class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            req_path = self.path.split("?", 1)[0]

            if req_path == "/manifest.json":
                p = os.path.join(base_dir, "manifest.json")
                if os.path.exists(p):
                    with open(p, "rb") as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(content)
                else:
                    self.send_response(404)
                    self.end_headers()
                return

            if req_path == "/avatar.jpg":
                for fname, ctype in [("avatar.jpg", "image/jpeg"), ("avatar.jpeg", "image/jpeg"), ("avatar.png", "image/png")]:
                    img_path = os.path.join(base_dir, fname)
                    if os.path.exists(img_path):
                        with open(img_path, "rb") as f:
                            content = f.read()
                        self.send_response(200)
                        self.send_header("Content-Type", ctype)
                        self.end_headers()
                        self.wfile.write(content)
                        return
                self.send_response(404)
                self.end_headers()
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
    print(f"Starting Nandu Algo Worker (ONLY BTC 4H Shield) on port {port}...", flush=True)
    server = HTTPServer(("0.0.0.0", port), DashboardHandler)
    server.serve_forever()
