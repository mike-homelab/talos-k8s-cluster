import psycopg2.extras
import yfinance as yf
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Optional

from config import (
    OLLAMA_CLASSIFY_MODEL,
    OLLAMA_EMBED_MODEL,
    OLLAMA_GEMMA_MODEL,
    OLLAMA_QWEN_MODEL,
    STATE,
    is_nse_market_open,
    normalize_symbol,
)
from db import get_conn, get_watchlist
from services.indicators import add_indicator_columns, ind_from_row, score_setup
from services.news import invalidate_ticker_cache

router = APIRouter(prefix="/api", tags=["dashboard"])


class WatchlistItem(BaseModel):
    symbol: str
    name: Optional[str] = ""


@router.get("/health")
def health():
    return {
        "ok": True,
        "market_open": is_nse_market_open(),
        "scanning": STATE["scanning"],
        "scan_mode": STATE["scan_mode"],
        "last_scan": STATE["last_scan"],
        "next_scan": STATE["next_scan"],
        "models": {
            "analyst": OLLAMA_QWEN_MODEL,
            "multimodal": OLLAMA_GEMMA_MODEL,
            "embed": OLLAMA_EMBED_MODEL,
            "classifier": OLLAMA_CLASSIFY_MODEL,
        },
    }


@router.get("/watchlist")
def api_watchlist():
    return get_watchlist()


@router.post("/watchlist")
def add_watchlist(item: WatchlistItem):
    sym = normalize_symbol(item.symbol)
    nm = (item.name or "").strip() or sym.replace(".NS", "")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO watchlist (symbol, name) VALUES (%s, %s) ON CONFLICT (symbol) DO UPDATE SET name = EXCLUDED.name",
            (sym, nm),
        )
        conn.commit()
    invalidate_ticker_cache(sym)
    return {"symbol": sym, "name": nm}


@router.delete("/watchlist/{symbol}")
def del_watchlist(symbol: str):
    sym = normalize_symbol(symbol)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM watchlist WHERE symbol = %s", (sym,))
        conn.commit()
    invalidate_ticker_cache(sym)
    return {"deleted": sym}


@router.get("/chart/{symbol}")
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


@router.get("/dashboard")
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

    # Top AI Recommendations card: top BUY setups + top SELL/avoid alerts
    recommendations = []
    for s in latest_signals:
        if s["action"] in ("BUY", "SELL"):
            px = float(s["price"])
            sl = float(s["stop_loss"] or px * 0.97)
            tgt = float(s["target"] or px * 1.06)
            risk = max(abs(px - sl), 0.01)
            rr = round(abs(tgt - px) / risk, 2)
            recommendations.append({
                "symbol": s["symbol"],
                "action": s["action"],
                "score": float(s["score"]),
                "price": px,
                "stop_loss": sl,
                "target": tgt,
                "risk_reward": rr,
                "qty_1k": max(1, int(1000 // px)) if px <= 1000 else 0,
                "llm_sentiment": s["llm_sentiment"],
                "thesis": s["thesis"],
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
            "market_open": is_nse_market_open(),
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
            "scan_mode": STATE["scan_mode"],
            "last_scan": STATE["last_scan"],
            "next_scan": STATE["next_scan"],
            "last_news_scan": STATE["last_news_scan"],
            "last_error": STATE["last_error"],
            "model": OLLAMA_QWEN_MODEL,
        },
        "recommendations": recommendations[:6],
        "watchlist": wl_enriched,
        "open_trades": open_trades,
        "closed_trades": closed_trades,
        "signals": latest_signals,
    }
