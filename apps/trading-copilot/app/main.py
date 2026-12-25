import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import feedparser
import httpx
import numpy as np
import pandas as pd
import psycopg2
import psycopg2.extras
import yfinance as yf
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("trading-copilot")

DB_HOST = os.getenv("POSTGRES_HOST", "postgres")
DB_NAME = os.getenv("POSTGRES_DB", "trading")
DB_USER = os.getenv("POSTGRES_USER", "trading")
DB_PASS = os.getenv("POSTGRES_PASSWORD", "trading-dev-password-change-me")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
STARTING_CASH = float(os.getenv("STARTING_CASH", "100000"))
MAX_POSITIONS = int(os.getenv("MAX_POSITIONS", "5"))
POSITION_PCT = float(os.getenv("POSITION_PCT", "0.18"))
SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "1800"))  # 30 min

WATCHLIST = [
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS",
    "SBIN.NS", "ITC.NS", "BHARTIARTL.NS", "LT.NS", "KOTAKBANK.NS",
    "NIFTYBEES.NS", "BANKBEES.NS", "JUNIORBEES.NS",
]

NEWS_FEEDS = [
    ("ET Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Livemint Markets", "https://www.livemint.com/rss/markets"),
    ("Moneycontrol", "https://www.moneycontrol.com/rss/marketreports.xml"),
]

STATE: Dict[str, Any] = {"scanning": False, "last_scan": None, "last_error": None}


def get_conn():
    return psycopg2.connect(host=DB_HOST, dbname=DB_NAME, user=DB_USER, password=DB_PASS)


def init_db():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS portfolio (
                id INT PRIMARY KEY DEFAULT 1,
                cash NUMERIC(14,2) NOT NULL,
                starting_cash NUMERIC(14,2) NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS trades (
                id SERIAL PRIMARY KEY,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                qty INT NOT NULL,
                entry_price NUMERIC(12,2) NOT NULL,
                exit_price NUMERIC(12,2),
                stop_loss NUMERIC(12,2) NOT NULL,
                target NUMERIC(12,2) NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                fees NUMERIC(10,2) NOT NULL DEFAULT 0,
                pnl NUMERIC(14,2),
                pnl_pct NUMERIC(8,2),
                confidence NUMERIC(5,2),
                thesis TEXT,
                exit_reason TEXT,
                opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                closed_at TIMESTAMPTZ
            );
            CREATE TABLE IF NOT EXISTS signals (
                id SERIAL PRIMARY KEY,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                price NUMERIC(12,2) NOT NULL,
                score NUMERIC(6,2) NOT NULL,
                rsi NUMERIC(6,2),
                ema20 NUMERIC(12,2),
                ema50 NUMERIC(12,2),
                atr NUMERIC(12,2),
                stop_loss NUMERIC(12,2),
                target NUMERIC(12,2),
                thesis TEXT,
                llm_sentiment TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS news_items (
                id SERIAL PRIMARY KEY,
                source TEXT NOT NULL,
                title TEXT NOT NULL UNIQUE,
                link TEXT,
                published TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)
        cur.execute("SELECT COUNT(*) FROM portfolio WHERE id = 1")
        if cur.fetchone()[0] == 0:
            cur.execute(
                "INSERT INTO portfolio (id, cash, starting_cash) VALUES (1, %s, %s)",
                (STARTING_CASH, STARTING_CASH),
            )
        conn.commit()


def calc_indian_cnc_fees(buy_value: float, sell_value: float) -> float:
    """Approximate Zerodha equity delivery (CNC) charges: STT + stamp + exchange + GST + DP."""
    turnover = buy_value + sell_value
    stt = turnover * 0.001  # 0.1% on buy & sell
    stamp = buy_value * 0.00015
    exch = turnover * 0.0000325
    sebi = turnover * 0.000001
    gst = (exch + sebi) * 0.18
    dp = 15.93 if sell_value > 0 else 0.0
    return round(stt + stamp + exch + sebi + gst + dp, 2)


def compute_indicators(df: pd.DataFrame) -> Dict[str, float]:
    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    vol = df["Volume"].astype(float)

    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    macd_sig = macd.ewm(span=9, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()

    avg_vol = vol.rolling(20).mean().iloc[-1]
    vol_ratio = float(vol.iloc[-1] / avg_vol) if avg_vol and avg_vol > 0 else 1.0

    return {
        "price": round(float(close.iloc[-1]), 2),
        "ema20": round(float(ema20.iloc[-1]), 2),
        "ema50": round(float(ema50.iloc[-1]), 2),
        "rsi": round(float(rsi.iloc[-1]) if not np.isnan(rsi.iloc[-1]) else 50.0, 2),
        "macd": round(float(macd.iloc[-1]), 3),
        "macd_sig": round(float(macd_sig.iloc[-1]), 3),
        "atr": round(float(atr.iloc[-1]) if not np.isnan(atr.iloc[-1]) else float(close.iloc[-1]) * 0.02, 2),
        "vol_ratio": round(vol_ratio, 2),
    }


def score_setup(ind: Dict[str, float]) -> Dict[str, Any]:
    score = 50.0
    reasons = []
    if ind["price"] > ind["ema20"] > ind["ema50"]:
        score += 20
        reasons.append("Uptrend (Price > EMA20 > EMA50)")
    elif ind["price"] > ind["ema50"]:
        score += 8
        reasons.append("Above EMA50")
    else:
        score -= 15
        reasons.append("Below EMA50")

    if 42 <= ind["rsi"] <= 64:
        score += 12
        reasons.append(f"Healthy RSI ({ind['rsi']})")
    elif ind["rsi"] > 72:
        score -= 12
        reasons.append(f"Overbought RSI ({ind['rsi']})")
    elif ind["rsi"] < 35:
        score += 8
        reasons.append(f"Oversold bounce zone ({ind['rsi']})")

    if ind["macd"] > ind["macd_sig"]:
        score += 10
        reasons.append("MACD bullish")
    else:
        score -= 8
        reasons.append("MACD bearish")

    if ind["vol_ratio"] >= 1.2:
        score += 8
        reasons.append(f"Strong volume ({ind['vol_ratio']}x)")

    score = max(0.0, min(100.0, round(score, 1)))
    if score >= 68:
        action = "BUY"
    elif score <= 38:
        action = "SELL"
    else:
        action = "HOLD"

    atr = max(ind["atr"], ind["price"] * 0.015)
    stop_loss = round(ind["price"] - 1.5 * atr, 2)
    target = round(ind["price"] + 3.0 * atr, 2)
    return {
        "action": action,
        "score": score,
        "stop_loss": stop_loss,
        "target": target,
        "reasons": "; ".join(reasons),
    }


def fetch_news() -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for source, url in NEWS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:12]:
                title = re.sub(r"\s+", " ", entry.get("title", "")).strip()
                if title:
                    items.append({
                        "source": source,
                        "title": title,
                        "link": entry.get("link", ""),
                        "published": entry.get("published", ""),
                    })
        except Exception as exc:
            log.warning("RSS error %s: %s", source, exc)
    if items:
        with get_conn() as conn, conn.cursor() as cur:
            for it in items:
                cur.execute(
                    """INSERT INTO news_items (source, title, link, published)
                       VALUES (%s, %s, %s, %s) ON CONFLICT (title) DO NOTHING""",
                    (it["source"], it["title"], it["link"], it["published"]),
                )
            conn.commit()
    return items


async def ask_llm(symbol: str, ind: Dict[str, float], setup: Dict[str, Any], headlines: List[str]) -> Dict[str, str]:
    prompt = (
        f"You are a concise Wall Street swing-trading analyst covering NSE India.\n"
        f"Stock: {symbol} | Price: INR {ind['price']} | EMA20: {ind['ema20']} | EMA50: {ind['ema50']} | "
        f"RSI14: {ind['rsi']} | MACD: {ind['macd']} vs sig {ind['macd_sig']} | VolRatio: {ind['vol_ratio']}x\n"
        f"Technical signal: {setup['action']} (score {setup['score']}/100, {setup['reasons']}).\n"
        f"Recent headlines:\n- " + "\n- ".join(headlines[:6]) + "\n"
        f'Respond ONLY as JSON: {{"sentiment":"BULLISH|NEUTRAL|BEARISH","thesis":"max 2 short sentences"}}'
    )
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            r = await client.post(
                f"{OLLAMA_URL}/api/generate",
                json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "format": "json"},
            )
            r.raise_for_status()
            raw = r.json().get("response", "{}")
            parsed = json.loads(raw)
            return {
                "sentiment": str(parsed.get("sentiment", "NEUTRAL")).upper(),
                "thesis": str(parsed.get("thesis", setup["reasons"]))[:320],
            }
    except Exception as exc:
        log.info("LLM unavailable (%s), using technical thesis", exc)
        return {"sentiment": "NEUTRAL", "thesis": setup["reasons"]}


async def run_scan():
    if STATE["scanning"]:
        return {"status": "already_running"}
    STATE["scanning"] = True
    STATE["last_error"] = None
    try:
        log.info("Starting market scan for %d NSE tickers...", len(WATCHLIST))
        news = fetch_news()
        headlines = [n["title"] for n in news[:10]] or ["No fresh headlines fetched."]

        latest_prices: Dict[str, float] = {}
        new_signals = 0

        for symbol in WATCHLIST:
            try:
                df = yf.download(symbol, period="6mo", interval="1d", progress=False, auto_adjust=True)
                if df is None or len(df) < 55:
                    continue
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                ind = compute_indicators(df)
                latest_prices[symbol] = ind["price"]
                setup = score_setup(ind)

                # Ask local LLM on actionable setups to save GPU time
                if setup["action"] in ("BUY", "SELL"):
                    llm = await ask_llm(symbol, ind, setup, headlines)
                else:
                    llm = {"sentiment": "NEUTRAL", "thesis": setup["reasons"]}

                with get_conn() as conn, conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO signals
                           (symbol, action, price, score, rsi, ema20, ema50, atr, stop_loss, target, thesis, llm_sentiment)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (
                            symbol, setup["action"], ind["price"], setup["score"],
                            ind["rsi"], ind["ema20"], ind["ema50"], ind["atr"],
                            setup["stop_loss"], setup["target"], llm["thesis"], llm["sentiment"],
                        ),
                    )
                    conn.commit()
                    new_signals += 1

                # Paper-trade execution logic
                with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute("SELECT * FROM trades WHERE symbol = %s AND status = 'OPEN'", (symbol,))
                    open_trade = cur.fetchone()

                    if open_trade:
                        px = ind["price"]
                        exit_reason = None
                        if px >= float(open_trade["target"]):
                            exit_reason = "TARGET_HIT"
                        elif px <= float(open_trade["stop_loss"]):
                            exit_reason = "STOP_LOSS"
                        elif setup["action"] == "SELL" and llm["sentiment"] != "BULLISH":
                            exit_reason = "SIGNAL_EXIT"

                        if exit_reason:
                            qty = int(open_trade["qty"])
                            buy_val = float(open_trade["entry_price"]) * qty
                            sell_val = px * qty
                            fees = calc_indian_cnc_fees(buy_val, sell_val)
                            pnl = round((sell_val - buy_val) - fees, 2)
                            pnl_pct = round((pnl / buy_val) * 100, 2) if buy_val else 0.0
                            cur.execute(
                                """UPDATE trades SET status='CLOSED', exit_price=%s, fees=%s, pnl=%s,
                                   pnl_pct=%s, exit_reason=%s, closed_at=NOW() WHERE id=%s""",
                                (px, fees, pnl, pnl_pct, exit_reason, open_trade["id"]),
                            )
                            cur.execute(
                                "UPDATE portfolio SET cash = cash + %s, updated_at = NOW() WHERE id = 1",
                                (sell_val - fees,),
                            )
                            conn.commit()
                            log.info("Mock SELL %s x%d @ %.2f (%s) PnL=%.2f", symbol, qty, px, exit_reason, pnl)

                    elif setup["action"] == "BUY" and llm["sentiment"] != "BEARISH":
                        cur.execute("SELECT COUNT(*) AS cnt FROM trades WHERE status = 'OPEN'")
                        open_cnt = cur.fetchone()["cnt"]
                        cur.execute("SELECT cash FROM portfolio WHERE id = 1")
                        cash = float(cur.fetchone()["cash"])
                        alloc = min(cash, STARTING_CASH * POSITION_PCT)
                        qty = int(alloc // ind["price"])
                        if open_cnt < MAX_POSITIONS and qty >= 1:
                            buy_val = qty * ind["price"]
                            buy_fee = calc_indian_cnc_fees(buy_val, 0.0)
                            if cash >= buy_val + buy_fee:
                                cur.execute(
                                    """INSERT INTO trades
                                       (symbol, side, qty, entry_price, stop_loss, target, fees, confidence, thesis)
                                       VALUES (%s,'BUY',%s,%s,%s,%s,%s,%s,%s)""",
                                    (
                                        symbol, qty, ind["price"], setup["stop_loss"],
                                        setup["target"], buy_fee, setup["score"], llm["thesis"],
                                    ),
                                )
                                cur.execute(
                                    "UPDATE portfolio SET cash = cash - %s, updated_at = NOW() WHERE id = 1",
                                    (buy_val + buy_fee,),
                                )
                                conn.commit()
                                log.info("Mock BUY %s x%d @ %.2f (score=%.1f)", symbol, qty, ind["price"], setup["score"])
            except Exception as exc:
                log.warning("Ticker error %s: %s", symbol, exc)

        STATE["last_scan"] = datetime.now(timezone.utc).isoformat()
        return {"status": "ok", "signals": new_signals, "prices_updated": len(latest_prices)}
    except Exception as exc:
        STATE["last_error"] = str(exc)
        log.exception("Scan failed")
        return {"status": "error", "error": str(exc)}
    finally:
        STATE["scanning"] = False


async def scheduler_loop():
    await asyncio.sleep(5)
    while True:
        await run_scan()
        await asyncio.sleep(SCAN_INTERVAL_SEC)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    for _ in range(20):
        try:
            init_db()
            break
        except Exception as exc:
            log.warning("Waiting for Postgres: %s", exc)
            await asyncio.sleep(3)
    task = asyncio.create_task(scheduler_loop())
    yield
    task.cancel()


app = FastAPI(title="NSE AI Paper-Trading Copilot", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
def index():
    return Path("/app/index.html").read_text(encoding="utf-8")


@app.get("/api/health")
def health():
    return {"ok": True, "scanning": STATE["scanning"], "last_scan": STATE["last_scan"], "model": OLLAMA_MODEL}


@app.post("/api/scan")
async def trigger_scan():
    if STATE["scanning"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    asyncio.create_task(run_scan())
    return {"status": "started"}


@app.get("/api/dashboard")
def dashboard():
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM portfolio WHERE id = 1")
        portfolio = cur.fetchone()
        cur.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY opened_at DESC")
        open_trades = cur.fetchall()
        cur.execute("SELECT * FROM trades WHERE status = 'CLOSED' ORDER BY closed_at DESC LIMIT 50")
        closed_trades = cur.fetchall()
        cur.execute("""
            SELECT DISTINCT ON (symbol) *
            FROM signals
            ORDER BY symbol, created_at DESC
        """)
        latest_signals = sorted(cur.fetchall(), key=lambda x: float(x["score"]), reverse=True)
        cur.execute("SELECT * FROM news_items ORDER BY created_at DESC LIMIT 20")
        news = cur.fetchall()

    price_map = {s["symbol"]: float(s["price"]) for s in latest_signals}
    invested_mkt = 0.0
    unrealized_pnl = 0.0
    for t in open_trades:
        cur_px = price_map.get(t["symbol"], float(t["entry_price"]))
        t["current_price"] = cur_px
        upnl = (cur_px - float(t["entry_price"])) * int(t["qty"])
        t["unrealized_pnl"] = round(upnl, 2)
        t["unrealized_pct"] = round((upnl / (float(t["entry_price"]) * int(t["qty"]))) * 100, 2)
        invested_mkt += cur_px * int(t["qty"])
        unrealized_pnl += upnl

    realized_pnl = sum(float(t["pnl"] or 0) for t in closed_trades)
    wins = sum(1 for t in closed_trades if float(t["pnl"] or 0) > 0)
    win_rate = round((wins / len(closed_trades)) * 100, 1) if closed_trades else 0.0
    cash = float(portfolio["cash"])
    starting = float(portfolio["starting_cash"])
    equity = round(cash + invested_mkt, 2)
    total_pnl = round(equity - starting, 2)
    total_pnl_pct = round((total_pnl / starting) * 100, 2) if starting else 0.0

    return {
        "summary": {
            "starting_cash": starting,
            "cash": round(cash, 2),
            "invested": round(invested_mkt, 2),
            "equity": equity,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl_pct,
            "realized_pnl": round(realized_pnl, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "win_rate": win_rate,
            "open_count": len(open_trades),
            "closed_count": len(closed_trades),
            "inr_1000_equiv": round(1000 * (1 + total_pnl_pct / 100), 2),
            "scanning": STATE["scanning"],
            "last_scan": STATE["last_scan"],
            "last_error": STATE["last_error"],
            "model": OLLAMA_MODEL,
        },
        "open_trades": open_trades,
        "closed_trades": closed_trades,
        "signals": latest_signals,
        "news": news,
    }
