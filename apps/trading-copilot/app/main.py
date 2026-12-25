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
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("trading-copilot")

DB_HOST = os.getenv("POSTGRES_HOST", "postgres")
DB_NAME = os.getenv("POSTGRES_DB", "trading")
DB_USER = os.getenv("POSTGRES_USER", "trading")
DB_PASS = os.getenv("POSTGRES_PASSWORD", "trading-dev-password-change-me")

# Shared decoupled GPU services (ai-inference namespace)
OLLAMA_QWEN_URL = os.getenv("OLLAMA_QWEN_URL", "http://ollama-qwen.ai-inference.svc.cluster.local:11434")
OLLAMA_QWEN_MODEL = os.getenv("OLLAMA_QWEN_MODEL", "qwen3.5:9b")
OLLAMA_GEMMA_URL = os.getenv("OLLAMA_GEMMA_URL", "http://ollama-gemma.ai-inference.svc.cluster.local:11434")
OLLAMA_GEMMA_MODEL = os.getenv("OLLAMA_GEMMA_MODEL", "gemma4:12b")
OLLAMA_EMBED_URL = os.getenv("OLLAMA_EMBED_URL", "http://ollama-embed.ai-inference.svc.cluster.local:11434")
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "bge-m3")
OLLAMA_CLASSIFY_MODEL = os.getenv("OLLAMA_CLASSIFY_MODEL", "qwen3:4b")

STARTING_CASH = float(os.getenv("STARTING_CASH", "100000"))
MAX_POSITIONS = int(os.getenv("MAX_POSITIONS", "5"))
POSITION_PCT = float(os.getenv("POSITION_PCT", "0.18"))
SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "1800"))

DEFAULT_WATCHLIST = [
    ("RELIANCE.NS", "Reliance Industries"),
    ("TCS.NS", "Tata Consultancy Services"),
    ("HDFCBANK.NS", "HDFC Bank"),
    ("INFY.NS", "Infosys"),
    ("ICICIBANK.NS", "ICICI Bank"),
    ("SBIN.NS", "State Bank of India"),
    ("ITC.NS", "ITC Ltd"),
    ("BHARTIARTL.NS", "Bharti Airtel"),
    ("LT.NS", "Larsen & Toubro"),
    ("KOTAKBANK.NS", "Kotak Mahindra Bank"),
    ("NIFTYBEES.NS", "Nippon India Nifty 50 BeES"),
    ("BANKBEES.NS", "Nippon India Bank BeES"),
    ("JUNIORBEES.NS", "Nippon India Junior BeES"),
]

NEWS_FEEDS = [
    ("ET Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Livemint Markets", "https://www.livemint.com/rss/markets"),
    ("Moneycontrol", "https://www.moneycontrol.com/rss/marketreports.xml"),
]

STATE: Dict[str, Any] = {"scanning": False, "last_scan": None, "last_error": None}
_TICKER_EMBED_CACHE: Dict[str, List[float]] = {}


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
            CREATE TABLE IF NOT EXISTS watchlist (
                symbol TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                added_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
                source TEXT NOT NULL DEFAULT 'AUTO',
                opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                closed_at TIMESTAMPTZ
            );
            ALTER TABLE trades ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'AUTO';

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
                sentiment TEXT DEFAULT 'NEUTRAL',
                matched_symbol TEXT DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            ALTER TABLE news_items ADD COLUMN IF NOT EXISTS sentiment TEXT DEFAULT 'NEUTRAL';
            ALTER TABLE news_items ADD COLUMN IF NOT EXISTS matched_symbol TEXT DEFAULT '';
        """)
        cur.execute("SELECT COUNT(*) FROM portfolio WHERE id = 1")
        if cur.fetchone()[0] == 0:
            cur.execute(
                "INSERT INTO portfolio (id, cash, starting_cash) VALUES (1, %s, %s)",
                (STARTING_CASH, STARTING_CASH),
            )
        cur.execute("SELECT COUNT(*) FROM watchlist")
        if cur.fetchone()[0] == 0:
            for sym, nm in DEFAULT_WATCHLIST:
                cur.execute(
                    "INSERT INTO watchlist (symbol, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (sym, nm),
                )
        conn.commit()


def normalize_symbol(raw: str) -> str:
    s = raw.strip().upper()
    if not s:
        raise HTTPException(status_code=400, detail="Symbol required")
    if "." not in s:
        s += ".NS"
    return s


def get_watchlist() -> List[Dict[str, str]]:
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT symbol, name FROM watchlist ORDER BY symbol")
        return cur.fetchall()


def calc_indian_cnc_fees(buy_value: float, sell_value: float) -> float:
    """Realistic Zerodha equity delivery (CNC) charges: STT + stamp + exch + SEBI + GST + DP."""
    turnover = buy_value + sell_value
    stt = turnover * 0.001
    stamp = buy_value * 0.00015
    exch = turnover * 0.0000325
    sebi = turnover * 0.000001
    gst = (exch + sebi) * 0.18
    dp = 15.93 if sell_value > 0 else 0.0
    return round(stt + stamp + exch + sebi + gst + dp, 2)


def add_indicator_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    vol = df["Volume"].astype(float)

    df["ema20"] = close.ewm(span=20, adjust=False).mean()
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = (100 - (100 / (1 + rs))).fillna(50.0)

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean().fillna(close * 0.02)
    df["vol_avg"] = vol.rolling(20).mean().replace(0, np.nan)
    df["vol_ratio"] = (vol / df["vol_avg"]).fillna(1.0)
    return df


def ind_from_row(row: pd.Series) -> Dict[str, float]:
    return {
        "price": round(float(row["Close"]), 2),
        "ema20": round(float(row["ema20"]), 2),
        "ema50": round(float(row["ema50"]), 2),
        "rsi": round(float(row["rsi"]), 2),
        "macd": round(float(row["macd"]), 3),
        "macd_sig": round(float(row["macd_sig"]), 3),
        "atr": round(float(row["atr"]), 2),
        "vol_ratio": round(float(row["vol_ratio"]), 2),
    }


def score_setup(ind: Dict[str, float], news_sentiment: str = "NEUTRAL") -> Dict[str, Any]:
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
        reasons.append(f"Oversold zone ({ind['rsi']})")

    if ind["macd"] > ind["macd_sig"]:
        score += 10
        reasons.append("MACD bullish")
    else:
        score -= 8
        reasons.append("MACD bearish")

    if ind["vol_ratio"] >= 1.2:
        score += 8
        reasons.append(f"Strong vol ({ind['vol_ratio']}x)")

    if news_sentiment == "POSITIVE":
        score += 6
        reasons.append("Positive news")
    elif news_sentiment == "NEGATIVE":
        score -= 8
        reasons.append("Negative news")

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
    return {"action": action, "score": score, "stop_loss": stop_loss, "target": target, "reasons": "; ".join(reasons)}


async def embed_text(text: str) -> Optional[List[float]]:
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"{OLLAMA_EMBED_URL}/api/embed",
                json={"model": OLLAMA_EMBED_MODEL, "input": text},
            )
            r.raise_for_status()
            embs = r.json().get("embeddings", [])
            return embs[0] if embs else None
    except Exception as exc:
        log.debug("Embed error: %s", exc)
        return None


def cosine_sim(a: List[float], b: List[float]) -> float:
    va, vb = np.array(a, dtype=np.float32), np.array(b, dtype=np.float32)
    denom = np.linalg.norm(va) * np.linalg.norm(vb)
    return float(np.dot(va, vb) / denom) if denom > 0 else 0.0


async def classify_headline(title: str) -> str:
    """Fast sentiment classifier using qwen3:4b on RTX 3060 via /api/chat + think=false."""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"{OLLAMA_EMBED_URL}/api/chat",
                json={
                    "model": OLLAMA_CLASSIFY_MODEL,
                    "stream": False,
                    "think": False,
                    "format": "json",
                    "messages": [
                        {"role": "system", "content": 'You classify Indian stock market headlines. Reply ONLY JSON: {"label":"POSITIVE"|"NEGATIVE"|"NEUTRAL"}'},
                        {"role": "user", "content": title},
                    ],
                },
            )
            r.raise_for_status()
            content = r.json().get("message", {}).get("content", "{}")
            label = str(json.loads(content).get("label", "NEUTRAL")).upper()
            return label if label in ("POSITIVE", "NEGATIVE", "NEUTRAL") else "NEUTRAL"
    except Exception:
        return "NEUTRAL"


async def fetch_and_score_news(watchlist: List[Dict[str, str]]) -> List[Dict[str, str]]:
    # Cache ticker embeddings once on RTX 3060 (bge-m3, ~0.08s each)
    for w in watchlist:
        sym = w["symbol"]
        if sym not in _TICKER_EMBED_CACHE:
            label = f"{sym.replace('.NS','')} {w['name']} NSE India stock"
            vec = await embed_text(label)
            if vec:
                _TICKER_EMBED_CACHE[sym] = vec

    raw_items: List[Dict[str, str]] = []
    for source, url in NEWS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:10]:
                title = re.sub(r"\s+", " ", entry.get("title", "")).strip()
                if title:
                    raw_items.append({
                        "source": source,
                        "title": title,
                        "link": entry.get("link", ""),
                        "published": entry.get("published", ""),
                    })
        except Exception as exc:
            log.warning("RSS error %s: %s", source, exc)

    if not raw_items:
        return []

    # Check which titles are already in DB to avoid redundant GPU calls
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT title FROM news_items WHERE title = ANY(%s)", ([x["title"] for x in raw_items],))
        existing = {r[0] for r in cur.fetchall()}

    new_items = [x for x in raw_items if x["title"] not in existing]
    for it in new_items[:15]:
        it["sentiment"] = await classify_headline(it["title"])
        it["matched_symbol"] = ""
        # Match by keyword first, then bge-m3 cosine similarity
        up = it["title"].upper()
        for w in watchlist:
            base = w["symbol"].replace(".NS", "")
            nm = (w["name"] or "").split()[0].upper() if w["name"] else ""
            if base in up or (len(nm) >= 4 and nm in up):
                it["matched_symbol"] = w["symbol"]
                break
        if not it["matched_symbol"] and _TICKER_EMBED_CACHE:
            emb = await embed_text(it["title"])
            if emb:
                best_sym, best_sim = "", 0.0
                for sym, tvec in _TICKER_EMBED_CACHE.items():
                    sim = cosine_sim(emb, tvec)
                    if sim > best_sim:
                        best_sim, best_sym = sim, sym
                if best_sim >= 0.56:
                    it["matched_symbol"] = best_sym

    with get_conn() as conn, conn.cursor() as cur:
        for it in new_items[:15]:
            cur.execute(
                """INSERT INTO news_items (source, title, link, published, sentiment, matched_symbol)
                   VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (title) DO NOTHING""",
                (it["source"], it["title"], it["link"], it["published"], it["sentiment"], it["matched_symbol"]),
            )
        conn.commit()
    return new_items


async def ask_llm(symbol: str, ind: Dict[str, float], setup: Dict[str, Any], headlines: List[str]) -> Dict[str, str]:
    prompt = (
        f"Stock: {symbol} | Price: INR {ind['price']} | EMA20: {ind['ema20']} | EMA50: {ind['ema50']} | "
        f"RSI14: {ind['rsi']} | MACD: {ind['macd']} vs sig {ind['macd_sig']} | VolRatio: {ind['vol_ratio']}x\n"
        f"Signal: {setup['action']} ({setup['score']}/100: {setup['reasons']})\n"
        f"News:\n- " + "\n- ".join(headlines[:5])
    )
    try:
        async with httpx.AsyncClient(timeout=40.0) as client:
            r = await client.post(
                f"{OLLAMA_QWEN_URL}/api/chat",
                json={
                    "model": OLLAMA_QWEN_MODEL,
                    "stream": False,
                    "think": False,
                    "format": "json",
                    "messages": [
                        {"role": "system", "content": 'Concise NSE swing-trading analyst. Reply ONLY JSON: {"sentiment":"BULLISH"|"NEUTRAL"|"BEARISH","thesis":"max 2 crisp sentences with risk note"}'},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
            r.raise_for_status()
            parsed = json.loads(r.json().get("message", {}).get("content", "{}"))
            return {
                "sentiment": str(parsed.get("sentiment", "NEUTRAL")).upper(),
                "thesis": str(parsed.get("thesis", setup["reasons"]))[:360],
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
        watchlist = get_watchlist()
        log.info("Starting market scan for %d tickers...", len(watchlist))
        await fetch_and_score_news(watchlist)

        with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT title, sentiment, matched_symbol FROM news_items ORDER BY created_at DESC LIMIT 30")
            all_news = cur.fetchall()

        new_signals = 0
        for w in watchlist:
            symbol = w["symbol"]
            try:
                raw = yf.download(symbol, period="6mo", interval="1d", progress=False, auto_adjust=True)
                if raw is None or len(raw) < 55:
                    continue
                df = add_indicator_columns(raw)
                ind = ind_from_row(df.iloc[-1])

                matched = [n for n in all_news if n["matched_symbol"] == symbol]
                news_sent = "NEUTRAL"
                if matched:
                    pos = sum(1 for n in matched if n["sentiment"] == "POSITIVE")
                    neg = sum(1 for n in matched if n["sentiment"] == "NEGATIVE")
                    if pos > neg:
                        news_sent = "POSITIVE"
                    elif neg > pos:
                        news_sent = "NEGATIVE"

                setup = score_setup(ind, news_sent)
                headlines = [n["title"] for n in (matched or all_news)[:5]]

                if setup["action"] in ("BUY", "SELL"):
                    llm = await ask_llm(symbol, ind, setup, headlines)
                else:
                    llm = {"sentiment": news_sent, "thesis": setup["reasons"]}

                with get_conn() as conn, conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO signals
                           (symbol, action, price, score, rsi, ema20, ema50, atr, stop_loss, target, thesis, llm_sentiment)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (symbol, setup["action"], ind["price"], setup["score"], ind["rsi"],
                         ind["ema20"], ind["ema50"], ind["atr"], setup["stop_loss"], setup["target"],
                         llm["thesis"], llm["sentiment"]),
                    )
                    conn.commit()
                    new_signals += 1

                # Automated paper-trade execution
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
                                       (symbol, side, qty, entry_price, stop_loss, target, fees, confidence, thesis, source)
                                       VALUES (%s,'BUY',%s,%s,%s,%s,%s,%s,%s,'AUTO')""",
                                    (symbol, qty, ind["price"], setup["stop_loss"], setup["target"],
                                     buy_fee, setup["score"], llm["thesis"]),
                                )
                                cur.execute(
                                    "UPDATE portfolio SET cash = cash - %s, updated_at = NOW() WHERE id = 1",
                                    (buy_val + buy_fee,),
                                )
                                conn.commit()
            except Exception as exc:
                log.warning("Ticker error %s: %s", symbol, exc)

        STATE["last_scan"] = datetime.now(timezone.utc).isoformat()
        return {"status": "ok", "signals": new_signals}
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


app = FastAPI(title="NSE AI Trading Terminal v2", lifespan=lifespan)


class WatchlistItem(BaseModel):
    symbol: str
    name: Optional[str] = ""


class OrderRequest(BaseModel):
    symbol: str
    side: str = "BUY"
    qty: int
    stop_loss: Optional[float] = None
    target: Optional[float] = None
    thesis: Optional[str] = "Manual mock order"


class ChatRequest(BaseModel):
    message: str
    symbol: Optional[str] = None
    deep_think: bool = False


class ImageAnalyzeRequest(BaseModel):
    prompt: str = "Analyze this trading chart: trend, key support/resistance, and risk."
    image_base64: str


@app.get("/", response_class=HTMLResponse)
def index():
    return Path("/app/index.html").read_text(encoding="utf-8")


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "scanning": STATE["scanning"],
        "last_scan": STATE["last_scan"],
        "models": {
            "analyst": OLLAMA_QWEN_MODEL,
            "multimodal": OLLAMA_GEMMA_MODEL,
            "embed": OLLAMA_EMBED_MODEL,
            "classifier": OLLAMA_CLASSIFY_MODEL,
        },
    }


@app.post("/api/scan")
async def trigger_scan():
    if STATE["scanning"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    asyncio.create_task(run_scan())
    return {"status": "started"}


@app.get("/api/watchlist")
def api_watchlist():
    return get_watchlist()


@app.post("/api/watchlist")
def add_watchlist(item: WatchlistItem):
    sym = normalize_symbol(item.symbol)
    nm = item.name.strip() or sym.replace(".NS", "")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO watchlist (symbol, name) VALUES (%s, %s) ON CONFLICT (symbol) DO UPDATE SET name = EXCLUDED.name",
            (sym, nm),
        )
        conn.commit()
    _TICKER_EMBED_CACHE.pop(sym, None)
    return {"symbol": sym, "name": nm}


@app.delete("/api/watchlist/{symbol}")
def del_watchlist(symbol: str):
    sym = normalize_symbol(symbol)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM watchlist WHERE symbol = %s", (sym,))
        conn.commit()
    _TICKER_EMBED_CACHE.pop(sym, None)
    return {"deleted": sym}


@app.get("/api/chart/{symbol}")
def chart_data(symbol: str, period: str = Query("6mo", pattern="^(1mo|3mo|6mo|1y|2y)$")):
    sym = normalize_symbol(symbol)
    raw = yf.download(sym, period=period, interval="1d", progress=False, auto_adjust=True)
    if raw is None or len(raw) < 20:
        raise HTTPException(status_code=404, detail=f"No data for {sym}")
    df = add_indicator_columns(raw)
    candles, ema20, ema50, volume = [], [], [], []
    for ts, row in df.iterrows():
        t = ts.strftime("%Y-%m-%d")
        o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
        v = float(row["Volume"])
        candles.append({"time": t, "open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2)})
        ema20.append({"time": t, "value": round(float(row["ema20"]), 2)})
        ema50.append({"time": t, "value": round(float(row["ema50"]), 2)})
        volume.append({"time": t, "value": v, "color": "rgba(34,197,94,0.35)" if c >= o else "rgba(239,68,68,0.35)"})

    ind = ind_from_row(df.iloc[-1])
    setup = score_setup(ind)
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM trades WHERE symbol = %s ORDER BY opened_at DESC LIMIT 20", (sym,))
        trades = cur.fetchall()
    return {
        "symbol": sym,
        "indicators": ind,
        "setup": setup,
        "candles": candles,
        "ema20": ema20,
        "ema50": ema50,
        "volume": volume,
        "trades": trades,
    }


@app.get("/api/backtest/{symbol}")
def backtest(symbol: str, period: str = Query("2y", pattern="^(1y|2y|5y)$"), capital: float = 100000.0):
    sym = normalize_symbol(symbol)
    raw = yf.download(sym, period=period, interval="1d", progress=False, auto_adjust=True)
    if raw is None or len(raw) < 70:
        raise HTTPException(status_code=404, detail=f"Not enough history for {sym}")
    df = add_indicator_columns(raw).iloc[50:]

    cash = capital
    pos = None
    trades = []
    curve = []
    peak = capital
    max_dd = 0.0

    first_price = float(df["Close"].iloc[0])
    bh_shares = capital / first_price

    for ts, row in df.iterrows():
        t = ts.strftime("%Y-%m-%d")
        ind = ind_from_row(row)
        setup = score_setup(ind)
        px = ind["price"]

        if pos:
            exit_reason = None
            if px >= pos["target"]:
                exit_reason = "TARGET_HIT"
            elif px <= pos["stop_loss"]:
                exit_reason = "STOP_LOSS"
            elif setup["action"] == "SELL":
                exit_reason = "SIGNAL_EXIT"
            if exit_reason:
                buy_val = pos["qty"] * pos["entry"]
                sell_val = pos["qty"] * px
                fees = calc_indian_cnc_fees(buy_val, sell_val)
                pnl = round((sell_val - buy_val) - fees, 2)
                cash += sell_val - fees
                trades.append({
                    "entry_date": pos["date"], "exit_date": t, "qty": pos["qty"],
                    "entry": pos["entry"], "exit": px, "fees": fees, "pnl": pnl,
                    "reason": exit_reason,
                })
                pos = None
        elif setup["action"] == "BUY":
            qty = int((cash * 0.95) // px)
            if qty >= 1:
                buy_val = qty * px
                buy_fee = calc_indian_cnc_fees(buy_val, 0.0)
                if cash >= buy_val + buy_fee:
                    cash -= buy_val + buy_fee
                    pos = {"date": t, "qty": qty, "entry": px, "stop_loss": setup["stop_loss"], "target": setup["target"]}

        equity = cash + (pos["qty"] * px if pos else 0.0)
        peak = max(peak, equity)
        dd = ((equity - peak) / peak) * 100 if peak else 0.0
        max_dd = min(max_dd, dd)
        curve.append({"time": t, "strategy": round(equity, 2), "buy_hold": round(bh_shares * px, 2)})

    final_eq = curve[-1]["strategy"]
    bh_eq = curve[-1]["buy_hold"]
    wins = [x for x in trades if x["pnl"] > 0]
    losses = [x for x in trades if x["pnl"] <= 0]
    gross_win = sum(x["pnl"] for x in wins)
    gross_loss = abs(sum(x["pnl"] for x in losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)

    return {
        "symbol": sym,
        "period": period,
        "capital": capital,
        "final_equity": round(final_eq, 2),
        "return_pct": round(((final_eq - capital) / capital) * 100, 2),
        "buy_hold_return_pct": round(((bh_eq - capital) / capital) * 100, 2),
        "trades_count": len(trades),
        "win_rate": round((len(wins) / len(trades)) * 100, 1) if trades else 0.0,
        "max_drawdown_pct": round(max_dd, 2),
        "profit_factor": pf,
        "total_fees": round(sum(x["fees"] for x in trades), 2),
        "inr_1000_equiv": round(1000 * (final_eq / capital), 2),
        "curve": curve,
        "recent_trades": trades[-15:][::-1],
    }


@app.post("/api/orders")
def place_mock_order(order: OrderRequest):
    sym = normalize_symbol(order.symbol)
    if order.qty < 1:
        raise HTTPException(status_code=400, detail="Quantity must be >= 1")
    side = order.side.upper()
    raw = yf.download(sym, period="3mo", interval="1d", progress=False, auto_adjust=True)
    if raw is None or len(raw) < 20:
        raise HTTPException(status_code=404, detail=f"No price data for {sym}")
    df = add_indicator_columns(raw)
    ind = ind_from_row(df.iloc[-1])
    setup = score_setup(ind)
    px = ind["price"]

    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        if side == "BUY":
            buy_val = order.qty * px
            fee = calc_indian_cnc_fees(buy_val, 0.0)
            cur.execute("SELECT cash FROM portfolio WHERE id = 1")
            cash = float(cur.fetchone()["cash"])
            if cash < buy_val + fee:
                raise HTTPException(status_code=400, detail=f"Insufficient cash (need INR {buy_val + fee:.2f})")
            sl = order.stop_loss if order.stop_loss else setup["stop_loss"]
            tgt = order.target if order.target else setup["target"]
            cur.execute(
                """INSERT INTO trades (symbol, side, qty, entry_price, stop_loss, target, fees, confidence, thesis, source)
                   VALUES (%s,'BUY',%s,%s,%s,%s,%s,%s,%s,'MANUAL') RETURNING *""",
                (sym, order.qty, px, sl, tgt, fee, setup["score"], order.thesis or "Manual mock order"),
            )
            trade = cur.fetchone()
            cur.execute("UPDATE portfolio SET cash = cash - %s, updated_at = NOW() WHERE id = 1", (buy_val + fee,))
            conn.commit()
            return trade
        elif side == "SELL":
            cur.execute("SELECT * FROM trades WHERE symbol = %s AND status = 'OPEN' ORDER BY opened_at LIMIT 1", (sym,))
            open_t = cur.fetchone()
            if not open_t:
                raise HTTPException(status_code=404, detail=f"No open position for {sym}")
            return _close_trade(cur, conn, open_t, px, "MANUAL_SELL")
        raise HTTPException(status_code=400, detail="side must be BUY or SELL")


def _close_trade(cur, conn, trade, px: float, reason: str):
    qty = int(trade["qty"])
    buy_val = float(trade["entry_price"]) * qty
    sell_val = px * qty
    fees = calc_indian_cnc_fees(buy_val, sell_val)
    pnl = round((sell_val - buy_val) - fees, 2)
    pnl_pct = round((pnl / buy_val) * 100, 2) if buy_val else 0.0
    cur.execute(
        """UPDATE trades SET status='CLOSED', exit_price=%s, fees=%s, pnl=%s, pnl_pct=%s,
           exit_reason=%s, closed_at=NOW() WHERE id=%s RETURNING *""",
        (px, fees, pnl, pnl_pct, reason, trade["id"]),
    )
    updated = cur.fetchone()
    cur.execute("UPDATE portfolio SET cash = cash + %s, updated_at = NOW() WHERE id = 1", (sell_val - fees,))
    conn.commit()
    return updated


@app.post("/api/trades/{trade_id}/close")
def close_trade(trade_id: int):
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM trades WHERE id = %s AND status = 'OPEN'", (trade_id,))
        trade = cur.fetchone()
        if not trade:
            raise HTTPException(status_code=404, detail="Open trade not found")
        raw = yf.download(trade["symbol"], period="5d", interval="1d", progress=False, auto_adjust=True)
        px = float(raw["Close"].iloc[-1]) if raw is not None and len(raw) else float(trade["entry_price"])
        if isinstance(raw.columns, pd.MultiIndex):
            px = float(raw["Close"].iloc[-1, 0])
        return _close_trade(cur, conn, trade, round(px, 2), "MANUAL_CLOSE")


@app.post("/api/chat")
async def ai_chat(req: ChatRequest):
    context_parts = []
    if req.symbol:
        sym = normalize_symbol(req.symbol)
        with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM signals WHERE symbol = %s ORDER BY created_at DESC LIMIT 1", (sym,))
            sig = cur.fetchone()
            cur.execute("SELECT title, sentiment FROM news_items WHERE matched_symbol = %s ORDER BY created_at DESC LIMIT 5", (sym,))
            news = cur.fetchall()
            cur.execute("SELECT * FROM trades WHERE symbol = %s AND status = 'OPEN'", (sym,))
            pos = cur.fetchone()
        if sig:
            context_parts.append(f"Selected {sym}: price={sig['price']}, signal={sig['action']} ({sig['score']}/100), RSI={sig['rsi']}, EMA20={sig['ema20']}, EMA50={sig['ema50']}, SL={sig['stop_loss']}, Target={sig['target']}")
        if pos:
            context_parts.append(f"Open position: {pos['qty']} shares @ {pos['entry_price']}")
        if news:
            context_parts.append("Matched news:\n" + "\n".join(f"- [{n['sentiment']}] {n['title']}" for n in news))

    sys_msg = (
        "You are a disciplined Wall Street & NSE India trading copilot for a personal paper-trading terminal. "
        "Give concise, actionable analysis with bull case, bear case, key levels (entry/SL/target), and risk reminder. "
        "Never guarantee returns."
    )
    user_content = ("\n\n".join(context_parts) + "\n\nQuestion: " + req.message) if context_parts else req.message

    timeout = 90.0 if req.deep_think else 45.0
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            f"{OLLAMA_QWEN_URL}/api/chat",
            json={
                "model": OLLAMA_QWEN_MODEL,
                "stream": False,
                "think": req.deep_think,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": user_content},
                ],
            },
        )
        r.raise_for_status()
        msg = r.json().get("message", {})
        return {
            "reply": msg.get("content", ""),
            "thinking": msg.get("thinking", "") if req.deep_think else "",
            "model": OLLAMA_QWEN_MODEL,
        }


@app.post("/api/analyze-image")
async def analyze_image(req: ImageAnalyzeRequest):
    """Multimodal chart screenshot analyzer powered by gemma4:12b on RTX 5060 Ti."""
    async with httpx.AsyncClient(timeout=90.0) as client:
        r = await client.post(
            f"{OLLAMA_GEMMA_URL}/api/chat",
            json={
                "model": OLLAMA_GEMMA_MODEL,
                "stream": False,
                "think": False,
                "messages": [
                    {"role": "user", "content": req.prompt, "images": [req.image_base64]},
                ],
            },
        )
        r.raise_for_status()
        return {"reply": r.json().get("message", {}).get("content", ""), "model": OLLAMA_GEMMA_MODEL}


@app.get("/api/dashboard")
def dashboard():
    watchlist = get_watchlist()
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM portfolio WHERE id = 1")
        portfolio = cur.fetchone()
        cur.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY opened_at DESC")
        open_trades = cur.fetchall()
        cur.execute("SELECT * FROM trades WHERE status = 'CLOSED' ORDER BY closed_at DESC LIMIT 50")
        closed_trades = cur.fetchall()
        cur.execute("SELECT DISTINCT ON (symbol) * FROM signals ORDER BY symbol, created_at DESC")
        latest_signals = sorted(cur.fetchall(), key=lambda x: float(x["score"]), reverse=True)
        cur.execute("SELECT * FROM news_items ORDER BY created_at DESC LIMIT 30")
        news = cur.fetchall()

    price_map = {s["symbol"]: float(s["price"]) for s in latest_signals}
    sig_map = {s["symbol"]: s for s in latest_signals}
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

    wl_enriched = []
    for w in watchlist:
        s = sig_map.get(w["symbol"])
        wl_enriched.append({
            "symbol": w["symbol"],
            "name": w["name"],
            "price": float(s["price"]) if s else None,
            "action": s["action"] if s else "WAIT",
            "score": float(s["score"]) if s else None,
            "rsi": float(s["rsi"]) if s else None,
        })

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
            "model": OLLAMA_QWEN_MODEL,
        },
        "watchlist": wl_enriched,
        "open_trades": open_trades,
        "closed_trades": closed_trades,
        "signals": latest_signals,
        "news": news,
    }
