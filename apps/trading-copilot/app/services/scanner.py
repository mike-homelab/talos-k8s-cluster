import asyncio
import logging
from datetime import datetime, timedelta, timezone

import psycopg2.extras
import yfinance as yf

from config import (
    MARKET_SCAN_SEC,
    MAX_POSITIONS,
    OFF_HOURS_NEWS_SEC,
    POSITION_PCT,
    STARTING_CASH,
    STATE,
    is_nse_market_open,
)
from db import get_conn, get_watchlist
from services.ai_clients import ask_analyst
from services.fees import calc_indian_cnc_fees
from services.indicators import add_indicator_columns, ind_from_row, score_setup
from services.news import fetch_and_score_news

log = logging.getLogger("trading-copilot.scanner")


async def run_news_only():
    if STATE["scanning"]:
        return {"status": "already_running"}
    STATE["scanning"] = True
    STATE["scan_mode"] = "NEWS"
    try:
        watchlist = get_watchlist()
        items = await fetch_and_score_news(watchlist)
        STATE["last_news_scan"] = datetime.now(timezone.utc).isoformat()
        return {"status": "ok", "mode": "NEWS", "new_articles": len(items)}
    except Exception as exc:
        STATE["last_error"] = str(exc)
        log.exception("News scan failed")
        return {"status": "error", "error": str(exc)}
    finally:
        STATE["scanning"] = False
        STATE["scan_mode"] = None


async def run_full_scan(source: str = "AUTO"):
    if STATE["scanning"]:
        return {"status": "already_running"}
    STATE["scanning"] = True
    STATE["scan_mode"] = f"FULL_{source}"
    STATE["last_error"] = None
    try:
        watchlist = get_watchlist()
        log.info("Starting %s scan for %d tickers...", source, len(watchlist))
        await fetch_and_score_news(watchlist)
        STATE["last_news_scan"] = datetime.now(timezone.utc).isoformat()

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
                llm = await ask_analyst(symbol, ind, setup, headlines) if setup["action"] in ("BUY", "SELL") else {"sentiment": news_sent, "thesis": setup["reasons"]}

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

                # Paper-trade execution (never touches real money)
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
                            cur.execute("UPDATE portfolio SET cash = cash + %s, updated_at = NOW() WHERE id = 1", (sell_val - fees,))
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
                                cur.execute("UPDATE portfolio SET cash = cash - %s, updated_at = NOW() WHERE id = 1", (buy_val + buy_fee,))
                                conn.commit()
            except Exception as exc:
                log.warning("Ticker error %s: %s", symbol, exc)

        STATE["last_scan"] = datetime.now(timezone.utc).isoformat()
        return {"status": "ok", "mode": f"FULL_{source}", "signals": new_signals}
    except Exception as exc:
        STATE["last_error"] = str(exc)
        log.exception("Full scan failed")
        return {"status": "error", "error": str(exc)}
    finally:
        STATE["scanning"] = False
        STATE["scan_mode"] = None


async def scheduler_loop():
    """Market-aware auto-scheduler: full scan every 15m in NSE hours, news-only outside hours."""
    await asyncio.sleep(5)
    # Run one initial full scan on startup so recommendations are populated immediately
    await run_full_scan("STARTUP")
    while True:
        wait_sec = MARKET_SCAN_SEC if is_nse_market_open() else OFF_HOURS_NEWS_SEC
        STATE["next_scan"] = (datetime.now(timezone.utc) + timedelta(seconds=wait_sec)).isoformat()
        await asyncio.sleep(wait_sec)
        if is_nse_market_open():
            await run_full_scan("AUTO")
        else:
            await run_news_only()
