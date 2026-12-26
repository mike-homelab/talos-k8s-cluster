import logging
import re
from typing import Dict, List

import feedparser

from config import NEWS_FEEDS
from db import get_conn
from services.ai_clients import analyze_headline, cosine_sim, embed_text

log = logging.getLogger("trading-copilot.news")
_TICKER_EMBED_CACHE: Dict[str, List[float]] = {}


def invalidate_ticker_cache(symbol: str):
    _TICKER_EMBED_CACHE.pop(symbol, None)


async def fetch_and_score_news(watchlist: List[Dict[str, str]], limit_new: int = 15) -> List[Dict[str, str]]:
    for w in watchlist:
        sym = w["symbol"]
        if sym not in _TICKER_EMBED_CACHE:
            vec = await embed_text(f"{sym.replace('.NS', '')} {w['name']} NSE India stock")
            if vec:
                _TICKER_EMBED_CACHE[sym] = vec

    raw_items: List[Dict[str, str]] = []
    for source, url in NEWS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:12]:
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

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT title FROM news_items WHERE title = ANY(%s)", ([x["title"] for x in raw_items],))
        existing = {r[0] for r in cur.fetchall()}

    new_items = [x for x in raw_items if x["title"] not in existing][:limit_new]
    for it in new_items:
        matched = ""
        up = it["title"].upper()
        for w in watchlist:
            base = w["symbol"].replace(".NS", "")
            nm = (w["name"] or "").split()[0].upper() if w["name"] else ""
            if base in up or (len(nm) >= 4 and nm in up):
                matched = w["symbol"]
                break
        if not matched and _TICKER_EMBED_CACHE:
            emb = await embed_text(it["title"])
            if emb:
                best_sym, best_sim = "", 0.0
                for sym, tvec in _TICKER_EMBED_CACHE.items():
                    sim = cosine_sim(emb, tvec)
                    if sim > best_sim:
                        best_sim, best_sym = sim, sym
                if best_sim >= 0.56:
                    matched = best_sym
        it["matched_symbol"] = matched
        ai = await analyze_headline(it["title"], matched)
        it["sentiment"] = ai["sentiment"]
        it["impact"] = ai["impact"]
        it["recommendation"] = ai["recommendation"]

    with get_conn() as conn, conn.cursor() as cur:
        for it in new_items:
            cur.execute(
                """INSERT INTO news_items (source, title, link, published, sentiment, matched_symbol, impact, recommendation)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (title) DO NOTHING""",
                (it["source"], it["title"], it["link"], it["published"],
                 it["sentiment"], it["matched_symbol"], it["impact"], it["recommendation"]),
            )
        conn.commit()
    return new_items
