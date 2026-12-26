import os
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

# Database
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

# Portfolio & risk defaults
STARTING_CASH = float(os.getenv("STARTING_CASH", "100000"))
MAX_POSITIONS = int(os.getenv("MAX_POSITIONS", "5"))
POSITION_PCT = float(os.getenv("POSITION_PCT", "0.18"))

# Market-aware auto-scan cadence
MARKET_SCAN_SEC = int(os.getenv("MARKET_SCAN_SEC", "900"))     # 15 min during NSE hours
OFF_HOURS_NEWS_SEC = int(os.getenv("OFF_HOURS_NEWS_SEC", "1800"))  # 30 min news-only outside hours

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

STATE = {
    "scanning": False,
    "scan_mode": None,
    "last_scan": None,
    "next_scan": None,
    "last_news_scan": None,
    "last_error": None,
}


def is_nse_market_open(now: datetime | None = None) -> bool:
    """True during NSE regular session: Mon-Fri, 09:15-15:30 IST."""
    dt = (now or datetime.now(IST)).astimezone(IST)
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


def normalize_symbol(raw: str) -> str:
    s = raw.strip().upper()
    if "." not in s:
        s += ".NS"
    return s
