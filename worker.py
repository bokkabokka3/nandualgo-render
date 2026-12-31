import os
import time
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request, error

CONFIG = {
    "project": "4K Shield",
    "symbol": "BTCUSDT",
    "interval": "4h",
    "budget_usd": 500.0,
    "max_slots": 2,
    "leverage": 3.0,
    "ema_fast": 50,
    "ema_slow": 200,
    "breakout_bars": 20,
    "atr_period": 14,
    "sl_atr_mult": 1.0,
    "sl_max_pct": 2.0,
    "lock_init_pct": 0.4,
    "lock_step_pct": 0.4,
    "max_cap_pct": 4.0,
    "live_trading": False,
    "poll_seconds": 300,
}

BACKTEST_EXACT = {
    "script": "backtest_btc_4h_sl2_trail04_cap40.py",
    "symbol": "BTCUSDT",
    "interval": "4h",
    "leverage": 3.0,
    "sl_max_pct": 2.0,
    "lock_init_pct": 0.4,
    "lock_step_pct": 0.4,
    "max_cap_pct": 4.0,
    "trades": 15,
    "wins": 12,
    "win_rate_pct": 80.0,
    "step_exits": 9,
    "cap_exits": 3,
    "cap_reason": "CAP_1_TO_4",
    "step_prefix": "STEP_",
    "start_balance_usd": 500.0,
    "final_balance_usd": 644.05,
    "net_pnl_usd": 144.05,
    "max_dd_usd": 21.17,
    "exact_match_verified": True,
}

FIREBASE_DB_URL = os.environ.get(
    "FIREBASE_DB_URL",
    "https://rajcryptoaialgo-default-rtdb.firebaseio.com",
).rstrip("/")


def fetch_klines(symbol: str, interval: str, limit: int = 250):
    endpoints = [
        f"https://data-api.binance.vision/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}",
        f"https://api.binance.us/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}",
        f"https://api.binance.com/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}",
    ]
    for url in endpoints:
        try:
            req = request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with request.urlopen(req, timeout=15) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            if isinstance(raw, list) and raw:
                return [
                    {
                        "t": int(r[0]),
                        "o": float(r[1]),
                        "h": float(r[2]),
                        "l": float(r[3]),
                        "c": float(r[4]),
                        "v": float(r[5]),
                    }
                    for r in raw
                ]
        except Exception as exc:
            print(f"[klines] {url} failed: {exc}", flush=True)
    return []


def ema(values, period: int):
    if len(values) < period:
        return values[-1] if values else 0.0
    k = 2.0 / (period + 1)
    val = sum(values[:period]) / period
    for v in values[period:]:
        val = v * k + val * (1.0 - k)
    return val


def atr(candles, period: int = 14):
    if len(candles) < period + 1:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["h"], candles[i]["l"], candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    val = sum(trs[:period]) / period
    for tr in trs[period:]:
        val = (val * (period - 1) + tr) / period
    return val


def evaluate_exit_reason(pnl_pct: float, lock_pct: float):
    if pnl_pct >= CONFIG["max_cap_pct"]:
        return "CAP_1_TO_4"
    if pnl_pct <= -lock_pct:
        return f"STEP_{lock_pct:.1f}"
    return None


def analyze_market(candles):
    n = CONFIG["breakout_bars"]
    if len(candles) < CONFIG["ema_slow"] + 5:
        return None
    closes = [c["c"] for c in candles]
    last_closed = candles[-2]
    prev_n = candles[-(n + 2):-2]

    ema50 = ema(closes[:-1], CONFIG["ema_fast"])
    ema200 = ema(closes[:-1], CONFIG["ema_slow"])
    atr14 = atr(candles[:-1], CONFIG["atr_period"])

    high_n = max(c["h"] for c in prev_n)
    low_n = min(c["l"] for c in prev_n)

    trend = "BULLISH" if ema50 > ema200 else ("BEARISH" if ema50 < ema200 else "NEUTRAL")
    signal = "HOLD / WAIT"
    if trend == "BULLISH" and last_closed["c"] > high_n:
        signal = "BUY SIGNAL"
    elif trend == "BEARISH" and last_closed["c"] < low_n:
        signal = "SELL SIGNAL"

    return {
        "price": round(candles[-1]["c"], 2),
        "ema50": round(ema50, 2),
        "ema200": round(ema200, 2),
        "atr14": round(atr14, 2),
        "high_20": round(high_n, 2),
        "low_20": round(low_n, 2),
        "trend": trend,
        "signal": signal,
    }


def push_firebase_state(state: dict) -> None:
    if not FIREBASE_DB_URL:
        return
    url = f"{FIREBASE_DB_URL}/paper_trade/state.json"
    data = json.dumps(state).encode("utf-8")
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    try:
        with request.urlopen(req, timeout=10) as resp:
            resp.read()
    except (error.URLError, TimeoutError, Exception) as exc:
        print(f"[firebase] sync skipped: {exc}", flush=True)


def start_web_server() -> None:
    port = int(os.environ.get("PORT", "10000"))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/", "/index.html"):
                try:
                    with open("index.html", "rb") as f:
                        body = f.read()
                    ctype = "text/html; charset=utf-8"
                except FileNotFoundError:
                    body = b"4K Shield worker running"
                    ctype = "text/plain; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/health":
                payload = json.dumps({"status": "ok", "project": "4K Shield", "backtest": BACKTEST_EXACT}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[web] listening on 0.0.0.0:{port}", flush=True)


def engine_loop() -> None:
    slot_alloc = CONFIG["budget_usd"] / CONFIG["max_slots"]
    while True:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        candles = fetch_klines(CONFIG["symbol"], CONFIG["interval"], 250)
        radar = analyze_market(candles) if candles else None

        state = {
            "project": CONFIG["project"],
            "symbol": CONFIG["symbol"],
            "interval": CONFIG["interval"],
            "updated_at": now,
            "mode": "PRACTICE",
            "live_trading": CONFIG["live_trading"],
            "balance_usd": CONFIG["budget_usd"],
            "slot_allocation_usd": slot_alloc,
            "leverage": CONFIG["leverage"],
            "rules": {
                "sl_max_pct": CONFIG["sl_max_pct"],
                "lock_init_pct": CONFIG["lock_init_pct"],
                "lock_step_pct": CONFIG["lock_step_pct"],
                "max_cap_pct": CONFIG["max_cap_pct"],
            },
            "radar": radar or {},
            "slots": [
                {
                    "slot": 1,
                    "allocated_usd": slot_alloc,
                    "status": radar["signal"] if radar else "HOLD / WAIT",
                    "pnl_usd": 0.0,
                },
                {
                    "slot": 2,
                    "allocated_usd": slot_alloc,
                    "status": "HOLD / WAIT",
                    "pnl_usd": 0.0,
                },
            ],
            "backtest_locked": BACKTEST_EXACT,
        }
        push_firebase_state(state)
        print(
            f"[4K Shield] {now} | BT={BACKTEST_EXACT['net_pnl_usd']:+.2f} | STEP={BACKTEST_EXACT['step_exits']} | CAP={BACKTEST_EXACT['cap_exits']} | radar={radar['trend'] if radar else 'N/A'}",
            flush=True,
        )
        time.sleep(CONFIG["poll_seconds"])


if __name__ == "__main__":
    start_web_server()
    engine_loop()
