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

# CoinDCX Futures API Configuration + Static Proxy Support
COINDCX_API_KEY = os.getenv("COINDCX_API_KEY", "").strip()
COINDCX_API_SECRET = os.getenv("COINDCX_API_SECRET", "").strip()
COINDCX_BASE_URL = os.getenv("COINDCX_BASE_URL", "https://api.coindcx.com").rstrip("/")
COINDCX_PROXY_URL = os.getenv("COINDCX_PROXY_URL", "").strip()
LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() in ("1", "true", "yes")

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
LEVERAGE = float(os.getenv("LEVERAGE", "10.0"))
DCA_TRANCHES = int(os.getenv("DCA_TRANCHES", "2"))
DCA_STEP_ATR = float(os.getenv("DCA_STEP_ATR", "1.0"))
PYRAMID_STEP_ATR = float(os.getenv("PYRAMID_STEP_ATR", "1.5"))
FEE_RATE = float(os.getenv("FEE_RATE", "0.0006"))
DRY_RUN = os.getenv("DRY_RUN", "true").lower() in ("1", "true", "yes")

MAX_HOLD_BARS_BTC = int(os.getenv("MAX_HOLD_BARS_BTC", "18"))
MAX_HOLD_BARS_GOLD = int(os.getenv("MAX_HOLD_BARS_GOLD", "48"))
MIN_BARS_BEFORE_LOSS_SWAP = int(os.getenv("MIN_BARS_BEFORE_LOSS_SWAP", "4"))
SWAP_LOSS_PCT = float(os.getenv("SWAP_LOSS_PCT", "-2.5"))
SWAP_SCORE_MARGIN = float(os.getenv("SWAP_SCORE_MARGIN", "0.15"))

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
    req = urllib.request.Request(url, headers={"User-Agent": "NanduAlgoRender/4.0"})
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
            headers={"Content-Type": "application/json", "User-Agent": "NanduAlgoRender/4.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except Exception as e:
        print(f"[FB PUT ERROR] {path}: {e}", flush=True)
        return None

def firebase_post(path, data):
    """Appends a new record to Firebase (used for permanent trade history logs)."""
    try:
        body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            f"{FIREBASE_BASE}/{path}.json",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "NanduAlgoRender/4.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except Exception as e:
        print(f"[FB POST ERROR] {path}: {e}", flush=True)
        return None

def log_trade_history(pos, exit_px, pnl, reason, is_live=False):
    """Saves every closed trade to Firebase for PnL Calendar & Yearly Stats."""
    now = int(time.time())
    date_str = time.strftime("%Y-%m-%d", time.gmtime(now + 19800))  # IST date
    record = {
        "symbol": pos.get("symbol", BTC_SYMBOL),
        "engine": pos.get("engine", ""),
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

def place_coindcx_order(symbol, side, size_usd, entry_price, reduce_only=False):
    pair = "B-PAXG_USDT" if "PAXG" in symbol else "B-BTC_USDT"
    qty = round(max(0.001, size_usd / max(1.0, entry_price)), 3)

    # Read live mode toggle directly from dashboard button (Firebase), fallback to env
    fb_live = firebase_get("config/live_trading")
    is_live = bool(fb_live) if fb_live is not None else LIVE_TRADING

    if not is_live:
        print(f"[COINDCX DRY] {side.upper()} {pair} qty={qty} (~${size_usd:.2f} @ ${entry_price:.2f}, reduce_only={reduce_only})", flush=True)
        return None
    if not COINDCX_API_KEY or not COINDCX_API_SECRET:
        print("[COINDCX ERROR] Missing COINDCX_API_KEY or COINDCX_API_SECRET in Render Env!", flush=True)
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
        "User-Agent": "NanduAlgoRender/4.0",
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

# ==============================================================================
# 4. ENGINE 1 (BTC 4H), ENGINE 2 (GOLD 1H), ENGINE 3 (BTC 15M E200)
# ==============================================================================
def run_b9_audit_score(candles_4h, ext_mult=0.45, sl_mult=1.6, trail_mult=3.5, lb=20):
    if len(candles_4h) < max(220, lb + 10):
        return 1000.0, 0.0
    closes = [c["c"] for c in candles_4h]
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    a14 = atr_series(candles_4h, 14)

    eq = 1000.0
    peak = eq
    max_dd = 0.0
    pos = None

    for i in range(max(205, lb), len(candles_4h) - 1):
        c = candles_4h[i]
        if pos is not None:
            exit_p = None
            if pos["side"] == "BUY":
                pos["best"] = max(pos["best"], c["h"])
                dyn_sl = max(pos["sl"], pos["best"] - trail_mult * pos["atr"])
                if c["l"] <= dyn_sl:
                    exit_p = dyn_sl
            else:
                pos["best"] = min(pos["best"], c["l"])
                dyn_sl = min(pos["sl"], pos["best"] + trail_mult * pos["atr"])
                if c["h"] >= dyn_sl:
                    exit_p = dyn_sl
            if exit_p is not None:
                gross = (exit_p - pos["en"]) * pos["qty"] if pos["side"] == "BUY" else (pos["en"] - exit_p) * pos["qty"]
                fees = (pos["en"] + exit_p) * FEE_RATE * pos["qty"]
                eq += gross - fees
                peak = max(peak, eq)
                if peak > 0:
                    max_dd = max(max_dd, (peak - eq) / peak)
                pos = None
                continue

        if None in (e50[i], e200[i], a14[i]) or a14[i] <= 0:
            continue
        hi_lb = max(x["h"] for x in candles_4h[i - lb : i])
        lo_lb = min(x["l"] for x in candles_4h[i - lb : i])
        rng = max(1e-9, hi_lb - lo_lb)
        nxt = candles_4h[i + 1]

        if e50[i] > e200[i] and (c["c"] - lo_lb) / rng >= ext_mult and c["c"] > c["o"]:
            en = nxt["o"] * (1.0 + FEE_RATE * 0.25)
            rd = sl_mult * a14[i]
            pos = {"side": "BUY", "en": en, "sl": en - rd, "atr": a14[i], "best": nxt["h"], "qty": (eq * 0.010) / rd}
        elif e50[i] < e200[i] and (hi_lb - c["c"]) / rng >= ext_mult and c["c"] < c["o"]:
            en = nxt["o"] * (1.0 - FEE_RATE * 0.25)
            rd = sl_mult * a14[i]
            pos = {"side": "SELL", "en": en, "sl": en + rd, "atr": a14[i], "best": nxt["l"], "qty": (eq * 0.010) / rd}

    return eq, max_dd

def analyze_btc():
    cs = fetch_klines(BTC_SYMBOL, BTC_INTERVAL, limit=600)
    closes = [x["c"] for x in cs]
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    atrs = atr_series(cs, 14)

    lb = 20
    i = len(cs) - 2
    c = cs[i]
    atr_val = atrs[i] or 0.0

    hi_lb = max(x["h"] for x in cs[i - lb : i])
    lo_lb = min(x["l"] for x in cs[i - lb : i])
    rng = max(1e-9, hi_lb - lo_lb)

    signal = "HOLD"
    if e50[i] and e200[i] and atr_val > 0:
        if e50[i] > e200[i] and (c["c"] - lo_lb) / rng >= 0.45 and c["c"] > c["o"]:
            signal = "BUY"
        elif e50[i] < e200[i] and (hi_lb - c["c"]) / rng >= 0.45 and c["c"] < c["o"]:
            signal = "SELL"

    entry_px = cs[-1]["c"]
    sl = round(entry_px - 1.6 * atr_val, 2) if signal == "BUY" else round(entry_px + 1.6 * atr_val, 2) if signal == "SELL" else None
    tp = round(entry_px + 3.5 * atr_val, 2) if signal == "BUY" else round(entry_px - 3.5 * atr_val, 2) if signal == "SELL" else None

    eq_90d, dd_90d = run_b9_audit_score(cs[-540:], 0.45, 1.6, 3.5, lb)
    score = round(max(0.5, min(3.5, 1.2 + max(0.0, (eq_90d - 1000.0) / 100.0) - min(0.5, dd_90d * 2.0))), 3)

    payload = {
        "symbol": BTC_SYMBOL,
        "interval": BTC_INTERVAL,
        "engine": "BTC_B9_4H",
        "close": round(entry_px, 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atr_val, 2),
        "audit_eq_90d": round(eq_90d, 2),
        "score": score,
        "signal": signal,
        "sl": sl,
        "tp": tp,
        "trail_mult": 3.5,
        "max_hold": MAX_HOLD_BARS_BTC,
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/BTCUSDT_4h", payload)
    return payload

def analyze_gold():
    cs = fetch_klines(GOLD_SYMBOL, GOLD_INTERVAL, limit=600)
    closes = [x["c"] for x in cs]
    e21 = ema_series(closes, 21)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    atrs = atr_series(cs, 14)

    i = len(cs) - 2
    c = cs[i]
    atr_val = atrs[i] or 0.0

    signal = "HOLD"
    spread_score = 1.15
    if e21[i] and e50[i] and e200[i] and e21[i - 1] and e50[i - 1] and atr_val > 0:
        cross_up = e21[i - 1] <= e50[i - 1] and e21[i] > e50[i]
        cross_dn = e21[i - 1] >= e50[i - 1] and e21[i] < e50[i]
        if c["c"] > e200[i] and cross_up:
            signal = "BUY"
        elif c["c"] < e200[i] and cross_dn:
            signal = "SELL"
        spread_score = round(min(2.6, 1.15 + abs(e21[i] - e50[i]) / atr_val), 3)

    entry_px = cs[-1]["c"]
    sl = round(entry_px - 1.8 * atr_val, 2) if signal == "BUY" else round(entry_px + 1.8 * atr_val, 2) if signal == "SELL" else None
    tp = round(entry_px + 3.0 * atr_val, 2) if signal == "BUY" else round(entry_px - 3.0 * atr_val, 2) if signal == "SELL" else None

    payload = {
        "symbol": GOLD_SYMBOL,
        "interval": GOLD_INTERVAL,
        "engine": "GOLD_EMA_1H",
        "close": round(entry_px, 2),
        "ema21": round(e21[i] or 0.0, 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atr_val, 2),
        "score": spread_score,
        "signal": signal,
        "sl": sl,
        "tp": tp,
        "trail_mult": 0.0,
        "max_hold": MAX_HOLD_BARS_GOLD,
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/PAXGUSDT_1h", payload)
    firebase_put("scanner/PAXGUSDT_4h", payload)
    return payload

def analyze_btc_15m():
    """Engine 3: Exact E200_TP2.0_SL1.8 strategy on BTCUSDT 15M (10x)."""
    cs = fetch_klines(BTC_SYMBOL, BTC_15M_INTERVAL, limit=400)
    closes = [x["c"] for x in cs]
    vols = [x["v"] for x in cs]
    e9 = ema_series(closes, 9)
    e21 = ema_series(closes, 21)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    vma20 = sma_series(vols, 20)
    atrs = atr_series(cs, 14)

    i = len(cs) - 2
    c = cs[i]
    atr_val = atrs[i] or 0.0
    vol_ratio = (c["v"] / vma20[i]) if (vma20[i] and vma20[i] > 0) else 1.0

    signal = "HOLD"
    if None not in (e9[i], e21[i], e50[i], e200[i], e9[i - 1], e21[i - 1]) and atr_val > 0:
        cross_up = e9[i - 1] <= e21[i - 1] and e9[i] > e21[i]
        cross_dn = e9[i - 1] >= e21[i - 1] and e9[i] < e21[i]
        if cross_up and c["c"] > e50[i] and c["c"] > e200[i] and vol_ratio >= 1.3:
            signal = "BUY"
        elif cross_dn and c["c"] < e50[i] and c["c"] < e200[i] and vol_ratio >= 1.3:
            signal = "SELL"

    entry_px = cs[-1]["c"]
    sl = round(entry_px - 1.8 * atr_val, 2) if signal == "BUY" else round(entry_px + 1.8 * atr_val, 2) if signal == "SELL" else None
    tp = round(entry_px + 2.0 * atr_val, 2) if signal == "BUY" else round(entry_px - 2.0 * atr_val, 2) if signal == "SELL" else None

    payload = {
        "symbol": "BTCUSDT_15M",
        "interval": BTC_15M_INTERVAL,
        "engine": "BTC_15M_E200",
        "close": round(entry_px, 2),
        "ema9": round(e9[i] or 0.0, 2),
        "ema21": round(e21[i] or 0.0, 2),
        "ema50": round(e50[i] or 0.0, 2),
        "ema200": round(e200[i] or 0.0, 2),
        "atr14": round(atr_val, 2),
        "vol_ratio": round(vol_ratio, 2),
        "score": 1.65,
        "signal": signal,
        "sl": sl,
        "tp": tp,
        "trail_mult": 0.0,
        "max_hold": 96,
        "updated_at": int(time.time()),
    }
    firebase_put("scanner/BTCUSDT_15m", payload)
    return payload

# ==============================================================================
# 5. $500 10x LEVERAGE + DCA + PYRAMIDING + SMART SLOT ROTATION + COINDCX API
# ==============================================================================
def _calc_pnl_net(pos, exit_price):
    gross = (exit_price - pos["entry"]) * pos["size"] if pos["side"] == "BUY" else (pos["entry"] - exit_price) * pos["size"]
    fees = (pos["entry"] + exit_price) * FEE_RATE * pos["size"]
    return gross - fees

def update_paper_bot(btc, gold, btc_15m=None):
    now = int(time.time())
    state = firebase_get("paper_trade/state") or {}
    balance = float(state.get("balance", BOT_BUDGET_USD))
    positions = state.get("positions", [])
    if not isinstance(positions, list):
        positions = []
    streak_losses = int(state.get("consecutive_losses", 0))
    paused_until = int(state.get("paused_until", 0))
    last_action = state.get("last_action", "Initialized")

    prices = {BTC_SYMBOL: btc["close"], GOLD_SYMBOL: gold["close"]}
    atrs = {BTC_SYMBOL: btc["atr14"], GOLD_SYMBOL: gold["atr14"]}
    engines_map = {BTC_SYMBOL: btc, GOLD_SYMBOL: gold}
    if btc_15m:
        prices["BTCUSDT_15M"] = btc_15m["close"]
        atrs["BTCUSDT_15M"] = btc_15m["atr14"]
        engines_map["BTCUSDT_15M"] = btc_15m

    remaining = []
    for p in positions:
        sym = p.get("symbol", BTC_SYMBOL)
        cur = float(prices.get(sym, p["entry"]))
        side = p["side"]
        atr_val = float(atrs.get(sym, 0.0))
        lev = float(p.get("leverage", LEVERAGE))
        p["bars_held"] = int(p.get("bars_held", 0)) + 1

        tranches = int(p.get("tranches", 1))
        max_tranches = int(p.get("max_tranches", DCA_TRANCHES))
        last_avg_px = float(p.get("last_avg_px", p["entry"]))
        step_dist = DCA_STEP_ATR * atr_val if atr_val > 0 else p["entry"] * 0.015
        pyr_dist = PYRAMID_STEP_ATR * atr_val if atr_val > 0 else p["entry"] * 0.025
        should_avg = (
            (side == "BUY" and cur <= last_avg_px - step_dist)
            or (side == "SELL" and cur >= last_avg_px + step_dist)
        )
        should_pyramid = (
            (side == "BUY" and cur >= last_avg_px + pyr_dist)
            or (side == "SELL" and cur <= last_avg_px - pyr_dist)
        )
        if tranches < max_tranches and (should_avg or should_pyramid) and cur > 0:
            add_margin = min(SLOT_BUDGET_USD / max_tranches, max(0.0, balance / (MAX_SLOTS * max_tranches)))
            add_notional = add_margin * lev
            if add_notional > 0:
                add_size = add_notional / cur
                old_size = float(p["size"])
                new_size = old_size + add_size
                avg_entry = ((float(p["entry"]) * old_size) + (cur * add_size)) / new_size
                p["entry"] = round(avg_entry, 4)
                p["size"] = new_size
                p["margin_usd"] = round(float(p.get("margin_usd", 0.0)) + add_margin, 2)
                p["notional_usd"] = round(float(p.get("notional_usd", 0.0)) + add_notional, 2)
                p["tranches"] = tranches + 1
                p["last_avg_px"] = cur
                eng_data = engines_map.get(sym, {})
                if should_pyramid:
                    p["sl"] = round(avg_entry, 4)
                    if eng_data.get("tp") is not None:
                        p["tp"] = eng_data["tp"]
                    last_action = f"PYRAMID #{p['tranches']} {sym} {side} {lev:.0f}x @ ${avg_entry:.2f} (SL->BE)"
                else:
                    if eng_data.get("sl") is not None:
                        p["sl"] = eng_data["sl"]
                    if eng_data.get("tp") is not None:
                        p["tp"] = eng_data["tp"]
                    last_action = f"AVG #{p['tranches']} {sym} {side} {lev:.0f}x @ ${avg_entry:.2f}"
                place_coindcx_order(sym, side, add_notional, cur, reduce_only=False)

        sl = p.get("sl")
        tp = p.get("tp")
        hit_sl = (side == "BUY" and sl and cur <= sl) or (side == "SELL" and sl and cur >= sl)
        hit_tp = (side == "BUY" and tp and cur >= tp) or (side == "SELL" and tp and cur <= tp)
        if hit_sl or hit_tp:
            exit_px = float(sl if hit_sl else tp)
            pnl = _calc_pnl_net(p, exit_px)
            balance += pnl
            close_side = "SELL" if side == "BUY" else "BUY"
            fb_live = firebase_get("config/live_trading")
            is_live_now = bool(fb_live) if fb_live is not None else LIVE_TRADING
            place_coindcx_order(sym, close_side, float(p.get("notional_usd", 0.0)), exit_px, reduce_only=True)
            reason = "TP Hit" if hit_tp else "Trail/SL Hit"
            log_trade_history(p, exit_px, pnl, reason, is_live=is_live_now)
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

    if now < paused_until:
        fb_live = firebase_get("config/live_trading")
        is_live = bool(fb_live) if fb_live is not None else LIVE_TRADING
        firebase_put("paper_trade/state", {
            "budget_usd": BOT_BUDGET_USD,
            "leverage": LEVERAGE,
            "balance": round(balance, 2),
            "positions": positions,
            "consecutive_losses": streak_losses,
            "paused_until": paused_until,
            "dry_run": not is_live,
            "live_trading": is_live,
            "broker": "CoinDCX",
            "last_action": f"Paused ({streak_losses} losses)",
            "updated_at": now,
        })
        return

    all_engines = [btc, gold] + ([btc_15m] if btc_15m else [])
    candidates = [d for d in all_engines if d.get("signal") in ("BUY", "SELL")]
    candidates.sort(key=lambda x: float(x.get("score", 1.0)), reverse=True)

    for data in candidates:
        sym = data["symbol"]
        sig = data["signal"]
        sig_score = float(data.get("score", 1.0))
        if any(p.get("symbol") == sym for p in positions):
            continue

        if len(positions) >= MAX_SLOTS:
            swap_idx = None
            swap_reason = ""
            for idx, p in enumerate(positions):
                psym = p.get("symbol", BTC_SYMBOL)
                pcur = prices.get(psym, p["entry"])
                entry = float(p["entry"])
                raw_pct = ((pcur - entry) / entry if p["side"] == "BUY" else (entry - pcur) / entry) - 2 * FEE_RATE
                pnl_pct = raw_pct * 100.0
                max_hold = MAX_HOLD_BARS_BTC if psym == BTC_SYMBOL else (96 if psym == "BTCUSDT_15M" else MAX_HOLD_BARS_GOLD)
                bars = int(p.get("bars_held", 0))

                if bars >= max_hold:
                    swap_idx = idx
                    swap_reason = f"TimeSwap {psym}({bars}b)"
                    break
                if bars >= MIN_BARS_BEFORE_LOSS_SWAP and pnl_pct <= SWAP_LOSS_PCT and sig_score > float(p.get("score", 1.0)) + SWAP_SCORE_MARGIN:
                    swap_idx = idx
                    swap_reason = f"LossSwap {psym}({pnl_pct:.1f}%)"
                    break

            if swap_idx is not None:
                old_p = positions.pop(swap_idx)
                old_px = prices.get(old_p["symbol"], old_p["entry"])
                realized = _calc_pnl_net(old_p, old_px)
                balance += realized
                close_side = "SELL" if old_p["side"] == "BUY" else "BUY"
                fb_live = firebase_get("config/live_trading")
                is_live_now = bool(fb_live) if fb_live is not None else LIVE_TRADING
                place_coindcx_order(old_p["symbol"], close_side, float(old_p.get("notional_usd", 0.0)), old_px, reduce_only=True)
                log_trade_history(old_p, old_px, realized, swap_reason, is_live=is_live_now)
                if realized < 0:
                    streak_losses += 1
                    if streak_losses >= MAX_CONSECUTIVE_LOSSES:
                        paused_until = now + PAUSE_SECONDS
                else:
                    streak_losses = 0
                last_action = f"{swap_reason} ({realized:+.2f}) -> {sym} {sig}"
            else:
                continue

        if len(positions) < MAX_SLOTS:
            entry = float(data["close"])
            first_margin = min(SLOT_BUDGET_USD / DCA_TRANCHES, max(0.0, balance / (MAX_SLOTS * DCA_TRANCHES)))
            first_notional = first_margin * LEVERAGE
            size = first_notional / entry if entry > 0 else 0.0
            positions.append({
                "symbol": sym,
                "engine": data["engine"],
                "side": sig,
                "leverage": LEVERAGE,
                "entry": entry,
                "last_avg_px": entry,
                "tranches": 1,
                "max_tranches": DCA_TRANCHES,
                "best_price": entry,
                "trail_mult": float(data.get("trail_mult", 0.0)),
                "score": sig_score,
                "bars_held": 0,
                "size": size,
                "margin_usd": round(first_margin, 2),
                "notional_usd": round(first_notional, 2),
                "sl": data["sl"],
                "tp": data["tp"],
                "opened_at": now,
            })
            place_coindcx_order(sym, sig, first_notional, entry, reduce_only=False)
    fb_live = firebase_get("config/live_trading")
    is_live = bool(fb_live) if fb_live is not None else LIVE_TRADING
    firebase_put("paper_trade/state", {
        "budget_usd": BOT_BUDGET_USD,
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

# ==============================================================================
# 6. TELUGU TRANSLATION & LIVE NEWS SENTIMENT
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

    if now >= _TRANSLATE_COOLDOWN_UNTIL["mymemory"]:
        try:
            q = urllib.parse.quote(clean_text)
            url = f"https://api.mymemory.translated.net/get?q={q}&langpair=en|te"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                res = json.loads(r.read().decode("utf-8"))
            translated = res.get("responseData", {}).get("translatedText", "").strip()
            if translated:
                _TRANSLATE_CACHE[clean_text] = translated
                return translated
        except Exception as e:
            if "429" in str(e):
                _TRANSLATE_COOLDOWN_UNTIL["mymemory"] = now + 1800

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
    global _LAST_NEWS_TS
    while True:
        try:
            btc = analyze_btc()
            gold = analyze_gold()
            btc_15m = analyze_btc_15m()
            update_paper_bot(btc, gold, btc_15m)
            now = time.time()
            if now - _LAST_NEWS_TS >= NEWS_INTERVAL_SEC:
                fetch_rss_sentiment("https://cointelegraph.com/rss/tag/bitcoin", "news/latest")
                fetch_rss_sentiment("https://news.google.com/rss/search?q=gold+price+XAUUSD&hl=en-US&gl=US&ceid=US:en", "news/gold")
                _LAST_NEWS_TS = now
            print(f"[SYNC OK] BTC4H:${btc['close']} ({btc['signal']}) | BTC15M:${btc_15m['close']} ({btc_15m['signal']}) | GOLD:${gold['close']} ({gold['signal']}) | BROKER=CoinDCX | LIVE={LIVE_TRADING}", flush=True)
        except Exception as e:
            print(f"[LOOP ERROR] {e}", flush=True)
        time.sleep(SCAN_INTERVAL_SEC)

class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            req_path = self.path.split("?", 1)[0]

            if req_path == "/manifest.json":
                manifest_path = os.path.join(base_dir, "manifest.json")
                if os.path.exists(manifest_path):
                    with open(manifest_path, "rb") as f:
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
                        self.send_header("Cache-Control", "no-cache")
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
    print(f"Starting Nandu Algo Dashboard & Worker (CoinDCX) on port {port}...", flush=True)
    server = HTTPServer(("0.0.0.0", port), DashboardHandler)
    server.serve_forever()
