import json
import logging
import time
from typing import Any, Dict, List, Optional

import httpx
import numpy as np

from config import (
    OLLAMA_CLASSIFY_MODEL,
    OLLAMA_EMBED_MODEL,
    OLLAMA_EMBED_URL,
    OLLAMA_GEMMA_MODEL,
    OLLAMA_GEMMA_URL,
    OLLAMA_QWEN_MODEL,
    OLLAMA_QWEN_URL,
)

log = logging.getLogger("trading-copilot.ai")


def cosine_sim(a: List[float], b: List[float]) -> float:
    va, vb = np.array(a, dtype=np.float32), np.array(b, dtype=np.float32)
    denom = np.linalg.norm(va) * np.linalg.norm(vb)
    return float(np.dot(va, vb) / denom) if denom > 0 else 0.0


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


async def analyze_headline(title: str, matched_symbol: str = "") -> Dict[str, str]:
    """Use qwen3:4b on RTX 3060 to classify sentiment, market impact, and 1-line action note."""
    ctx = f" (Stock: {matched_symbol})" if matched_symbol else ""
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(
                f"{OLLAMA_EMBED_URL}/api/chat",
                json={
                    "model": OLLAMA_CLASSIFY_MODEL,
                    "stream": False,
                    "think": False,
                    "format": "json",
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You analyze Indian stock market headlines for a swing trader. "
                                'Reply ONLY JSON: {"sentiment":"POSITIVE"|"NEGATIVE"|"NEUTRAL",'
                                '"impact":"HIGH"|"MEDIUM"|"LOW",'
                                '"recommendation":"short max 14 word watch/action idea"}'
                            ),
                        },
                        {"role": "user", "content": f"{title}{ctx}"},
                    ],
                },
            )
            r.raise_for_status()
            parsed = json.loads(r.json().get("message", {}).get("content", "{}"))
            sent = str(parsed.get("sentiment", "NEUTRAL")).upper()
            imp = str(parsed.get("impact", "MEDIUM")).upper()
            return {
                "sentiment": sent if sent in ("POSITIVE", "NEGATIVE", "NEUTRAL") else "NEUTRAL",
                "impact": imp if imp in ("HIGH", "MEDIUM", "LOW") else "MEDIUM",
                "recommendation": str(parsed.get("recommendation", ""))[:180],
            }
    except Exception:
        return {"sentiment": "NEUTRAL", "impact": "LOW", "recommendation": "Monitor price action for confirmation."}


async def ask_analyst(symbol: str, ind: Dict[str, float], setup: Dict[str, Any], headlines: List[str]) -> Dict[str, str]:
    """Fast trade thesis from qwen3.5:9b on RTX 5070 Ti (think=false for clean JSON)."""
    prompt = (
        f"Stock: {symbol} | Price: INR {ind['price']} | EMA20: {ind['ema20']} | EMA50: {ind['ema50']} | "
        f"RSI14: {ind['rsi']} | MACD: {ind['macd']} vs sig {ind['macd_sig']} | VolRatio: {ind['vol_ratio']}x\n"
        f"Signal: {setup['action']} ({setup['score']}/100: {setup['reasons']})\n"
        f"News:\n- " + "\n- ".join(headlines[:5])
    )
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            r = await client.post(
                f"{OLLAMA_QWEN_URL}/api/chat",
                json={
                    "model": OLLAMA_QWEN_MODEL,
                    "stream": False,
                    "think": False,
                    "format": "json",
                    "messages": [
                        {
                            "role": "system",
                            "content": 'Concise NSE swing-trading analyst. Reply ONLY JSON: {"sentiment":"BULLISH"|"NEUTRAL"|"BEARISH","thesis":"max 2 crisp sentences with risk note"}',
                        },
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
        log.info("Analyst LLM unavailable (%s), using technical thesis", exc)
        return {"sentiment": "NEUTRAL", "thesis": setup["reasons"]}


async def chat_with_qwen(system_prompt: str, user_prompt: str, deep_think: bool = False) -> Dict[str, str]:
    timeout = 90.0 if deep_think else 45.0
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            f"{OLLAMA_QWEN_URL}/api/chat",
            json={
                "model": OLLAMA_QWEN_MODEL,
                "stream": False,
                "think": deep_think,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        r.raise_for_status()
        msg = r.json().get("message", {})
        return {
            "reply": msg.get("content", ""),
            "thinking": msg.get("thinking", "") if deep_think else "",
            "model": OLLAMA_QWEN_MODEL,
        }


async def analyze_chart_image(prompt: str, image_base64: str) -> Dict[str, str]:
    async with httpx.AsyncClient(timeout=90.0) as client:
        r = await client.post(
            f"{OLLAMA_GEMMA_URL}/api/chat",
            json={
                "model": OLLAMA_GEMMA_MODEL,
                "stream": False,
                "think": False,
                "messages": [{"role": "user", "content": prompt, "images": [image_base64]}],
            },
        )
        r.raise_for_status()
        return {"reply": r.json().get("message", {}).get("content", ""), "model": OLLAMA_GEMMA_MODEL}


async def check_all_gpus() -> List[Dict[str, Any]]:
    checks = [
        ("RTX 5070 Ti • Analyst", OLLAMA_QWEN_URL, OLLAMA_QWEN_MODEL, "generate"),
        ("RTX 5060 Ti • Multimodal", OLLAMA_GEMMA_URL, OLLAMA_GEMMA_MODEL, "generate"),
        ("RTX 3060 • Embeddings", OLLAMA_EMBED_URL, OLLAMA_EMBED_MODEL, "embed"),
        ("RTX 3060 • Classifier", OLLAMA_EMBED_URL, OLLAMA_CLASSIFY_MODEL, "generate"),
    ]
    results = []
    async with httpx.AsyncClient(timeout=60.0) as client:
        for label, url, model, kind in checks:
            t0 = time.time()
            try:
                if kind == "embed":
                    r = await client.post(f"{url}/api/embed", json={"model": model, "input": "NSE ping"})
                    r.raise_for_status()
                    dim = len(r.json().get("embeddings", [[]])[0])
                    results.append({"name": label, "model": model, "ok": True, "latency_s": round(time.time() - t0, 2), "detail": f"dim={dim}"})
                else:
                    r = await client.post(
                        f"{url}/api/chat",
                        json={
                            "model": model, "stream": False, "think": False,
                            "messages": [{"role": "user", "content": "Reply OK"}],
                        },
                    )
                    r.raise_for_status()
                    txt = r.json().get("message", {}).get("content", "").strip()[:60]
                    results.append({"name": label, "model": model, "ok": True, "latency_s": round(time.time() - t0, 2), "detail": txt})
            except Exception as exc:
                results.append({"name": label, "model": model, "ok": False, "latency_s": round(time.time() - t0, 2), "detail": str(exc)[:100]})
    return results
