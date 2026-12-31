import datetime
import json
import os
import time
import urllib.request

BINANCE_BASE = os.getenv("BINANCE_BASE", "https://data-api.binance.vision/api/v3/klines")
FIREBASE_DB_URL = os.getenv(
    "FIREBASE_DB_URL",
    "https://rajcryptoaialgo-default-rtdb.firebaseio.com",
).rstrip("/")

CONFIG = {
    "project": "Nandu Algo",
    "symbol": os.getenv("SYMBOL", "BTCUSDT"),
    "interval": os.getenv("INTERVAL", "4h"),
    "limit": int(os.getenv("LIMIT", "1000")),
    "budget_usd": float(os.getenv("BUDGET_USD", "500.0")),
    "max_slots": int(os.getenv("MAX_SLOTS", "2")),
    "leverage": float(os.getenv("LEVERAGE", "3.0")),
    "fee_rate": float(os.getenv("FEE_RATE", "0.0006")),
    "max_risk_pct": float(os.getenv("MAX_RISK_PCT", "5.0")),
    "sl_atr_mult": float(os.getenv("SL_ATR_MULT", "1.0")),
    "sl_max_pct": float(os.getenv("SL_MAX_PCT", "2.0")),
    "step_pct": float(os.getenv("STEP_PCT", "1.0")),
    "lock_init_pct": float(os.getenv("LOCK_INIT_PCT", "0.4")),
    "lock_step_pct": float(os.getenv("LOCK_STEP_PCT", "0.4")),
    "max_cap_pct": float(os.getenv("MAX_CAP_PCT", "4.0")),
    "cap_mode": os.getenv("CAP_MODE", "LOCK_TRAIL").upper(),  # LOCK_TRAIL | HARD_CLOSE
    "body_min_ratio": float(os.getenv("BODY_MIN_RATIO", "0.60")),
    "vol_min_mult": float(os.getenv("VOL_MIN_MULT", "1.5")),
    "adx_min_val": float(os.getenv("ADX_MIN_VAL", "22.0")),
    "live_trading": os.getenv("LIVE_TRADING", "false").strip().lower() == "true",
    "poll_seconds": int(os.getenv("POLL_SECONDS", "900")),
    "run_once": os.getenv("RUN_ONCE", "0").strip() == "1",
    "live_state_file": os.getenv("LIVE_STATE_FILE", "nandu_algo_live_state.json"),
}


def _http_json(url, payload=None, method="GET"):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"User-Agent": "NanduAlgoWorker/4.0"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_klines(symbol, interval, limit=1000):
    url = f"{BINANCE_BASE}?symbol={symbol}&interval={interval}&limit={limit}"
    raw = _http_json(url, method="GET")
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


def calc_pnl_net(pos, exit_price, fee_rate):
    gross = (
        (exit_price - pos["entry"]) * pos["size"]
        if pos["side"] == "BUY"
        else (pos["entry"] - exit_price) * pos["size"]
    )
    fees = (pos["entry"] + exit_price) * fee_rate * pos["size"]
    return gross - fees


def fmt_ts(ts_ms):
    return datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")


def load_json_safe(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_json_safe(path, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def evaluate_locked_backtest(closed_candles, cfg):
    cs = closed_candles
    closes = [x["c"] for x in cs]
    vols = [x["v"] for x in cs]

    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    vma20 = sma_series(vols, 20)
    atrs = atr_series(cs, 14)
    adxs = adx_series(cs, 14)

    budget = cfg["budget_usd"]
    balance = budget
    peak = budget
    max_dd = 0.0
    positions = []
    trades = []
    last_signal = None

    lb = 20
    start_idx = max(205, lb + 2)

    for i in range(start_idx, len(cs)):
        c = cs[i]
        prev_c = cs[i - 1]
        atr_val = atrs[i] or 0.0
        ema50_val = e50[i]
        ema200_val = e200[i]
        adx_val = adxs[i]
        vol_ma = vma20[i]

        remaining = []
        for p in positions:
            side = p["side"]
            entry = p["entry"]

            if side == "BUY":
                fav_pct = (c["h"] - entry) / entry * 100.0
                steps_reached = int(fav_pct // cfg["step_pct"])
                if steps_reached >= 1 and steps_reached > p["step_level"]:
                    p["step_level"] = steps_reached
                    lock_pct = (
                        cfg["lock_init_pct"]
                        if steps_reached == 1
                        else min(cfg["max_cap_pct"] - cfg["lock_step_pct"], fav_pct - cfg["lock_step_pct"])
                    )
                    p["sl"] = max(p["sl"], entry * (1.0 + lock_pct / 100.0))

                if fav_pct >= cfg["max_cap_pct"]:
                    if cfg["cap_mode"] == "LOCK_TRAIL":
                        cap_sl = entry * (1.0 + (cfg["max_cap_pct"] - cfg["lock_step_pct"]) / 100.0)
                        p["sl"] = max(p["sl"], cap_sl)
                    else:
                        exit_px = entry * (1.0 + cfg["max_cap_pct"] / 100.0)
                        pnl = calc_pnl_net(p, exit_px, cfg["fee_rate"])
                        balance += pnl
                        trades.append({
                            "side": side,
                            "entry_time": p["entry_time"],
                            "exit_time": fmt_ts(c["t"]),
                            "entry": round(entry, 2),
                            "exit": round(exit_px, 2),
                            "pnl": round(pnl, 2),
                            "reason": "CAP_1_TO_4",
                        })
                        continue

                hit_sl = c["l"] <= p["sl"]
                worst_px = min(p["sl"], c["c"])
            else:
                fav_pct = (entry - c["l"]) / entry * 100.0
                steps_reached = int(fav_pct // cfg["step_pct"])
                if steps_reached >= 1 and steps_reached > p["step_level"]:
                    p["step_level"] = steps_reached
                    lock_pct = (
                        cfg["lock_init_pct"]
                        if steps_reached == 1
                        else min(cfg["max_cap_pct"] - cfg["lock_step_pct"], fav_pct - cfg["lock_step_pct"])
                    )
                    p["sl"] = min(p["sl"], entry * (1.0 - lock_pct / 100.0))

                if fav_pct >= cfg["max_cap_pct"]:
                    if cfg["cap_mode"] == "LOCK_TRAIL":
                        cap_sl = entry * (1.0 - (cfg["max_cap_pct"] - cfg["lock_step_pct"]) / 100.0)
                        p["sl"] = min(p["sl"], cap_sl)
                    else:
                        exit_px = entry * (1.0 - cfg["max_cap_pct"] / 100.0)
                        pnl = calc_pnl_net(p, exit_px, cfg["fee_rate"])
                        balance += pnl
                        trades.append({
                            "side": side,
                            "entry_time": p["entry_time"],
                            "exit_time": fmt_ts(c["t"]),
                            "entry": round(entry, 2),
                            "exit": round(exit_px, 2),
                            "pnl": round(pnl, 2),
                            "reason": "CAP_1_TO_4",
                        })
                        continue

                hit_sl = c["h"] >= p["sl"]
                worst_px = max(p["sl"], c["c"])

            max_loss_usd = -(budget * (cfg["max_risk_pct"] / 100.0))
            live_pnl = calc_pnl_net(p, c["c"], cfg["fee_rate"])
            hit_hard = live_pnl <= max_loss_usd

            if hit_sl or hit_hard:
                exit_px = worst_px if hit_hard else p["sl"]
                pnl = calc_pnl_net(p, exit_px, cfg["fee_rate"])
                balance += pnl
                reason = "HARD_SL" if hit_hard else (f"STEP_{p['step_level']}_TRAIL" if p["step_level"] > 0 else "SL")
                trades.append({
                    "side": side,
                    "entry_time": p["entry_time"],
                    "exit_time": fmt_ts(c["t"]),
                    "entry": round(entry, 2),
                    "exit": round(exit_px, 2),
                    "pnl": round(pnl, 2),
                    "reason": reason,
                })
            else:
                remaining.append(p)
        positions = remaining

        if ema50_val is not None and ema200_val is not None and atr_val > 0 and vol_ma and vol_ma > 0:
            prev_hi = max(x["h"] for x in cs[i - lb : i])
            prev_lo = min(x["l"] for x in cs[i - lb : i])
            rng_c = max(1e-9, c["h"] - c["l"])
            body_ratio = abs(c["c"] - c["o"]) / rng_c
            vol_ratio = c["v"] / vol_ma

            sig = None
            if c["c"] > prev_hi and prev_c["c"] <= prev_hi and c["c"] > ema50_val > ema200_val:
                sig = "BUY"
            elif c["c"] < prev_lo and prev_c["c"] >= prev_lo and c["c"] < ema50_val < ema200_val:
                sig = "SELL"

            if sig and body_ratio >= cfg["body_min_ratio"] and vol_ratio >= cfg["vol_min_mult"] and (adx_val or 0.0) >= cfg["adx_min_val"]:
                last_signal = {"side": sig, "time": fmt_ts(c["t"]), "price": round(c["c"], 2)}
                if len(positions) < cfg["max_slots"] and balance > 0:
                    entry = c["c"]
                    margin = balance / cfg["max_slots"]
                    notional = margin * cfg["leverage"]
                    size = notional / entry
                    risk_dist = min(cfg["sl_atr_mult"] * atr_val, entry * (cfg["sl_max_pct"] / 100.0))
                    sl = entry - risk_dist if sig == "BUY" else entry + risk_dist
                    positions.append({
                        "side": sig,
                        "entry": entry,
                        "entry_time": fmt_ts(c["t"]),
                        "size": size,
                        "sl": sl,
                        "step_level": 0,
                    })

        unrealized = sum(calc_pnl_net(p, c["c"], cfg["fee_rate"]) for p in positions)
        eq = balance + unrealized
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd

    last_c = cs[-1]
    last_e50 = e50[-1]
    last_e200 = e200[-1]
    last_atr = atrs[-1] or 0.0
    last_adx = adxs[-1] or 0.0
    last_vma = vma20[-1] or 1.0
    last_rng = max(1e-9, last_c["h"] - last_c["l"])
    last_body_pct = round(abs(last_c["c"] - last_c["o"]) / last_rng * 100.0, 1)
    last_vol_x = round(last_c["v"] / last_vma, 2)
    trend = "BULLISH" if (last_e50 and last_e200 and last_e50 > last_e200) else "BEARISH"

    wins = sum(1 for t in trades if t["pnl"] > 0)
    total = len(trades)
    win_rate = (wins / total * 100.0) if total else 0.0
    net_pnl = balance - budget
    gross_win = sum(t["pnl"] for t in trades if t["pnl"] > 0)
    gross_loss = abs(sum(t["pnl"] for t in trades if t["pnl"] <= 0))
    pf = (gross_win / gross_loss) if gross_loss > 0 else 99.0

    return {
        "project": cfg["project"],
        "symbol": cfg["symbol"],
        "interval": cfg["interval"],
        "leverage": cfg["leverage"],
        "live_trading": cfg["live_trading"],
        "cap_mode": cfg["cap_mode"],
        "closed_bar_time": fmt_ts(last_c["t"]),
        "price": round(last_c["c"], 2),
        "trend": trend,
        "ema50": round(last_e50 or 0.0, 2),
        "ema200": round(last_e200 or 0.0, 2),
        "atr14": round(last_atr, 2),
        "adx14": round(last_adx, 2),
        "body_pct": last_body_pct,
        "vol_ratio": last_vol_x,
        "trades": total,
        "wins": wins,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(pf, 2),
        "start_usd": budget,
        "final_usd": round(balance, 2),
        "net_pnl_usd": round(net_pnl, 2),
        "max_dd_usd": round(max_dd, 2),
        "open_positions_bt": len(positions),
        "last_signal": last_signal,
        "last_event": "WORKER_LOCKED_4H_SYNC",
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "trade_log": trades,
    }


def update_forward_state(closed_candle, cfg):
    prev = load_json_safe(cfg["live_state_file"]) or {
        "balance_usd": cfg["budget_usd"],
        "peak_usd": cfg["budget_usd"],
        "max_dd_usd": 0.0,
        "last_bar_t": 0,
        "positions": [],
        "trades": [],
    }
    if closed_candle["t"] <= prev.get("last_bar_t", 0):
        return prev

    balance = float(prev.get("balance_usd", cfg["budget_usd"]))
    peak = float(prev.get("peak_usd", balance))
    max_dd = float(prev.get("max_dd_usd", 0.0))
    positions = list(prev.get("positions", []))
    trades = list(prev.get("trades", []))

    remaining = []
    for p in positions:
        entry = float(p["entry"])
        side = p["side"]
        if side == "BUY":
            fav_pct = (closed_candle["h"] - entry) / entry * 100.0
            steps = int(fav_pct // cfg["step_pct"])
            if steps >= 1 and steps > int(p.get("step_level", 0)):
                p["step_level"] = steps
                lock_pct = cfg["lock_init_pct"] if steps == 1 else min(cfg["max_cap_pct"] - cfg["lock_step_pct"], fav_pct - cfg["lock_step_pct"])
                p["sl"] = max(float(p["sl"]), entry * (1.0 + lock_pct / 100.0))
            if fav_pct >= cfg["max_cap_pct"] and cfg["cap_mode"] == "LOCK_TRAIL":
                p["sl"] = max(float(p["sl"]), entry * (1.0 + (cfg["max_cap_pct"] - cfg["lock_step_pct"]) / 100.0))
            hit_sl = closed_candle["l"] <= float(p["sl"])
        else:
            fav_pct = (entry - closed_candle["l"]) / entry * 100.0
            steps = int(fav_pct // cfg["step_pct"])
            if steps >= 1 and steps > int(p.get("step_level", 0)):
                p["step_level"] = steps
                lock_pct = cfg["lock_init_pct"] if steps == 1 else min(cfg["max_cap_pct"] - cfg["lock_step_pct"], fav_pct - cfg["lock_step_pct"])
                p["sl"] = min(float(p["sl"]), entry * (1.0 - lock_pct / 100.0))
            if fav_pct >= cfg["max_cap_pct"] and cfg["cap_mode"] == "LOCK_TRAIL":
                p["sl"] = min(float(p["sl"]), entry * (1.0 - (cfg["max_cap_pct"] - cfg["lock_step_pct"]) / 100.0))
            hit_sl = closed_candle["h"] >= float(p["sl"])

        if hit_sl:
            exit_px = float(p["sl"])
            pnl = calc_pnl_net(p, exit_px, cfg["fee_rate"])
            balance += pnl
            trades.append({
                "side": side,
                "entry_time": p["entry_time"],
                "exit_time": fmt_ts(closed_candle["t"]),
                "entry": round(entry, 2),
                "exit": round(exit_px, 2),
                "pnl": round(pnl, 2),
                "reason": f"STEP_{p.get('step_level', 0)}_TRAIL" if p.get("step_level", 0) > 0 else "SL",
            })
        else:
            remaining.append(p)

    unrealized = sum(calc_pnl_net(p, closed_candle["c"], cfg["fee_rate"]) for p in remaining)
    eq = balance + unrealized
    if eq > peak:
        peak = eq
    max_dd = max(max_dd, peak - eq)

    state = {
        "balance_usd": round(balance, 2),
        "peak_usd": round(peak, 2),
        "max_dd_usd": round(max_dd, 2),
        "last_bar_t": closed_candle["t"],
        "positions": remaining,
        "trades": trades,
    }
    save_json_safe(cfg["live_state_file"], state)
    return state


def sync_state(bt_report, fwd_state, cfg):
    save_json_safe("nandu_algo_bt_report.json", bt_report)

    combined = dict(bt_report)
    combined["forward_test"] = {
        "balance_usd": fwd_state.get("balance_usd", cfg["budget_usd"]),
        "max_dd_usd": fwd_state.get("max_dd_usd", 0.0),
        "open_positions": len(fwd_state.get("positions", [])),
        "trades_count": len(fwd_state.get("trades", [])),
        "last_bar_time": fmt_ts(fwd_state["last_bar_t"]) if fwd_state.get("last_bar_t") else None,
    }

    if FIREBASE_DB_URL:
        try:
            _http_json(f"{FIREBASE_DB_URL}/paper_trade/state.json", payload=combined, method="PUT")
            _http_json(f"{FIREBASE_DB_URL}/paper_trade/live_state.json", payload=fwd_state, method="PUT")
        except Exception as exc:
            print(f"FIREBASE_SYNC_ERR: {exc}")


def run_worker():
    while True:
        try:
            raw_cs = fetch_klines(CONFIG["symbol"], CONFIG["interval"], CONFIG["limit"])
            closed_cs = raw_cs[:-1] if len(raw_cs) > 210 else raw_cs
            bt_report = evaluate_locked_backtest(closed_cs, CONFIG)
            fwd_state = update_forward_state(closed_cs[-1], CONFIG)
            sync_state(bt_report, fwd_state, CONFIG)
            print(
                f"WORKER_OK | LIVE={CONFIG['live_trading']} | CAP={CONFIG['cap_mode']} | "
                f"BT_PNL={bt_report['net_pnl_usd']:+.2f} | FWD_BAL=${fwd_state['balance_usd']:.2f}"
            )
        except Exception as exc:
            print(f"WORKER_ERR: {exc}")
        if CONFIG["run_once"]:
            break
        time.sleep(CONFIG["poll_seconds"])


if __name__ == "__main__":
    run_worker()
