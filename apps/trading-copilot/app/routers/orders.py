from typing import Optional

import pandas as pd
import psycopg2.extras
import yfinance as yf
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from config import normalize_symbol
from db import get_conn
from services.fees import calc_indian_cnc_fees
from services.indicators import add_indicator_columns, ind_from_row, score_setup

router = APIRouter(prefix="/api", tags=["orders"])


class OrderRequest(BaseModel):
    symbol: str
    side: str = "BUY"
    qty: int
    stop_loss: Optional[float] = None
    target: Optional[float] = None
    thesis: Optional[str] = "Manual mock order"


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


@router.post("/orders")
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


@router.post("/trades/{trade_id}/close")
def close_trade(trade_id: int):
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM trades WHERE id = %s AND status = 'OPEN'", (trade_id,))
        trade = cur.fetchone()
        if not trade:
            raise HTTPException(status_code=404, detail="Open trade not found")
        raw = yf.download(trade["symbol"], period="5d", interval="1d", progress=False, auto_adjust=True)
        if raw is not None and len(raw):
            px = float(raw["Close"].iloc[-1, 0]) if isinstance(raw.columns, pd.MultiIndex) else float(raw["Close"].iloc[-1])
        else:
            px = float(trade["entry_price"])
        return _close_trade(cur, conn, trade, round(px, 2), "MANUAL_CLOSE")
