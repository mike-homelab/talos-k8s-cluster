from typing import Optional

import psycopg2.extras
from fastapi import APIRouter
from pydantic import BaseModel

from config import normalize_symbol
from db import get_conn
from services.ai_clients import analyze_chart_image, chat_with_qwen

router = APIRouter(prefix="/api", tags=["ai-chat"])


class ChatRequest(BaseModel):
    message: str
    symbol: Optional[str] = None
    deep_think: bool = False


class ImageAnalyzeRequest(BaseModel):
    prompt: str = "Analyze this trading chart: trend, key support/resistance, and risk."
    image_base64: str


@router.post("/chat")
async def ai_chat(req: ChatRequest):
    context_parts = []
    if req.symbol:
        sym = normalize_symbol(req.symbol)
        with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM signals WHERE symbol = %s ORDER BY created_at DESC LIMIT 1", (sym,))
            sig = cur.fetchone()
            cur.execute(
                "SELECT title, sentiment, impact FROM news_items WHERE matched_symbol = %s ORDER BY created_at DESC LIMIT 5",
                (sym,),
            )
            news = cur.fetchall()
            cur.execute("SELECT * FROM trades WHERE symbol = %s AND status = 'OPEN'", (sym,))
            pos = cur.fetchone()
        if sig:
            context_parts.append(
                f"Selected {sym}: price={sig['price']}, signal={sig['action']} ({sig['score']}/100), "
                f"RSI={sig['rsi']}, EMA20={sig['ema20']}, EMA50={sig['ema50']}, SL={sig['stop_loss']}, Target={sig['target']}"
            )
        if pos:
            context_parts.append(f"Open position: {pos['qty']} shares @ {pos['entry_price']}")
        if news:
            context_parts.append("Matched news:\n" + "\n".join(f"- [{n['impact']}/{n['sentiment']}] {n['title']}" for n in news))

    sys_msg = (
        "You are a disciplined Wall Street & NSE India trading copilot for a personal paper-trading terminal. "
        "Give concise, actionable analysis with bull case, bear case, key levels (entry/SL/target), and risk reminder. "
        "Never guarantee returns."
    )
    user_content = ("\n\n".join(context_parts) + "\n\nQuestion: " + req.message) if context_parts else req.message
    return await chat_with_qwen(sys_msg, user_content, deep_think=req.deep_think)


@router.post("/analyze-image")
async def analyze_image(req: ImageAnalyzeRequest):
    return await analyze_chart_image(req.prompt, req.image_base64)
