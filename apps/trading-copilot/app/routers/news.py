from typing import Optional

import psycopg2.extras
from fastapi import APIRouter, Query

from db import get_conn

router = APIRouter(prefix="/api", tags=["news"])


@router.get("/news")
def list_news(
    sentiment: Optional[str] = Query(None),
    impact: Optional[str] = Query(None),
    symbol: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    clauses = []
    params = []
    if sentiment and sentiment.upper() in ("POSITIVE", "NEGATIVE", "NEUTRAL"):
        clauses.append("sentiment = %s")
        params.append(sentiment.upper())
    if impact and impact.upper() in ("HIGH", "MEDIUM", "LOW"):
        clauses.append("impact = %s")
        params.append(impact.upper())
    if symbol:
        s = symbol.strip().upper()
        if "." not in s:
            s += ".NS"
        clauses.append("matched_symbol = %s")
        params.append(s)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"""
        SELECT * FROM news_items
        {where}
        ORDER BY
            CASE impact WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END,
            created_at DESC
        LIMIT %s
    """
    params.append(limit)
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, tuple(params))
        items = cur.fetchall()
        cur.execute("SELECT COUNT(*) FILTER (WHERE impact='HIGH') AS high, COUNT(*) FILTER (WHERE sentiment='POSITIVE') AS pos, COUNT(*) FILTER (WHERE sentiment='NEGATIVE') AS neg, COUNT(*) AS total FROM news_items")
        stats = cur.fetchone()
    return {"stats": stats, "items": items}
