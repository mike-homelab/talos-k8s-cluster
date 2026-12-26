import asyncio

from fastapi import APIRouter, HTTPException, Query

from config import STATE, normalize_symbol
from services.ai_clients import check_all_gpus
from services.backtester import run_backtest, simulate_what_if
from services.scanner import run_full_scan, run_news_only

router = APIRouter(prefix="/api", tags=["test-lab"])


@router.post("/scan")
async def trigger_scan(mode: str = Query("full", pattern="^(full|news)$")):
    if STATE["scanning"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    if mode == "news":
        asyncio.create_task(run_news_only())
    else:
        asyncio.create_task(run_full_scan("MANUAL_LAB"))
    return {"status": "started", "mode": mode}


@router.get("/backtest/{symbol}")
def backtest(symbol: str, period: str = Query("2y", pattern="^(1y|2y|5y)$"), capital: float = 100000.0):
    sym = normalize_symbol(symbol)
    res = run_backtest(sym, period=period, capital=capital)
    if not res:
        raise HTTPException(status_code=404, detail=f"Not enough history for {sym}")
    return res


@router.get("/simulate/{symbol}")
def simulate(
    symbol: str,
    budget: float = Query(1000.0, gt=0),
    sl_mult: float = Query(1.5, gt=0.2, le=5.0),
    tgt_mult: float = Query(3.0, gt=0.5, le=10.0),
):
    sym = normalize_symbol(symbol)
    res = simulate_what_if(sym, budget=budget, sl_mult=sl_mult, tgt_mult=tgt_mult)
    if not res:
        raise HTTPException(status_code=404, detail=f"No price data for {sym}")
    return res


@router.get("/gpu-health")
async def gpu_health():
    return {"checks": await check_all_gpus()}
