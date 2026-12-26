import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from db import init_db
from routers import chat, dashboard, news, orders, test_lab
from services.scanner import scheduler_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("trading-copilot")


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


app = FastAPI(title="NSE AI Trading Terminal v3", lifespan=lifespan)

app.include_router(dashboard.router)
app.include_router(orders.router)
app.include_router(news.router)
app.include_router(test_lab.router)
app.include_router(chat.router)

static_dir = Path("/app/static")
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/", response_class=HTMLResponse)
def index():
    return (static_dir / "index.html").read_text(encoding="utf-8")
