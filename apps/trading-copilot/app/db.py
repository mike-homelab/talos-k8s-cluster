import psycopg2
import psycopg2.extras

from config import DB_HOST, DB_NAME, DB_PASS, DB_USER, DEFAULT_WATCHLIST, STARTING_CASH


def get_conn():
    return psycopg2.connect(host=DB_HOST, dbname=DB_NAME, user=DB_USER, password=DB_PASS)


def init_db():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS portfolio (
                id INT PRIMARY KEY DEFAULT 1,
                cash NUMERIC(14,2) NOT NULL,
                starting_cash NUMERIC(14,2) NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS watchlist (
                symbol TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                added_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS trades (
                id SERIAL PRIMARY KEY,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                qty INT NOT NULL,
                entry_price NUMERIC(12,2) NOT NULL,
                exit_price NUMERIC(12,2),
                stop_loss NUMERIC(12,2) NOT NULL,
                target NUMERIC(12,2) NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                fees NUMERIC(10,2) NOT NULL DEFAULT 0,
                pnl NUMERIC(14,2),
                pnl_pct NUMERIC(8,2),
                confidence NUMERIC(5,2),
                thesis TEXT,
                exit_reason TEXT,
                source TEXT NOT NULL DEFAULT 'AUTO',
                opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                closed_at TIMESTAMPTZ
            );
            ALTER TABLE trades ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'AUTO';

            CREATE TABLE IF NOT EXISTS signals (
                id SERIAL PRIMARY KEY,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                price NUMERIC(12,2) NOT NULL,
                score NUMERIC(6,2) NOT NULL,
                rsi NUMERIC(6,2),
                ema20 NUMERIC(12,2),
                ema50 NUMERIC(12,2),
                atr NUMERIC(12,2),
                stop_loss NUMERIC(12,2),
                target NUMERIC(12,2),
                thesis TEXT,
                llm_sentiment TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS news_items (
                id SERIAL PRIMARY KEY,
                source TEXT NOT NULL,
                title TEXT NOT NULL UNIQUE,
                link TEXT,
                published TEXT,
                sentiment TEXT DEFAULT 'NEUTRAL',
                matched_symbol TEXT DEFAULT '',
                impact TEXT DEFAULT 'MEDIUM',
                recommendation TEXT DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            ALTER TABLE news_items ADD COLUMN IF NOT EXISTS sentiment TEXT DEFAULT 'NEUTRAL';
            ALTER TABLE news_items ADD COLUMN IF NOT EXISTS matched_symbol TEXT DEFAULT '';
            ALTER TABLE news_items ADD COLUMN IF NOT EXISTS impact TEXT DEFAULT 'MEDIUM';
            ALTER TABLE news_items ADD COLUMN IF NOT EXISTS recommendation TEXT DEFAULT '';
        """)
        cur.execute("SELECT COUNT(*) FROM portfolio WHERE id = 1")
        if cur.fetchone()[0] == 0:
            cur.execute(
                "INSERT INTO portfolio (id, cash, starting_cash) VALUES (1, %s, %s)",
                (STARTING_CASH, STARTING_CASH),
            )
        cur.execute("SELECT COUNT(*) FROM watchlist")
        if cur.fetchone()[0] == 0:
            for sym, nm in DEFAULT_WATCHLIST:
                cur.execute(
                    "INSERT INTO watchlist (symbol, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (sym, nm),
                )
        conn.commit()


def get_watchlist():
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT symbol, name FROM watchlist ORDER BY symbol")
        return cur.fetchall()
