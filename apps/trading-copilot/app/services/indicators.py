from typing import Any, Dict

import numpy as np
import pandas as pd


def add_indicator_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    vol = df["Volume"].astype(float)

    df["ema20"] = close.ewm(span=20, adjust=False).mean()
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = (100 - (100 / (1 + rs))).fillna(50.0)

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean().fillna(close * 0.02)
    df["vol_avg"] = vol.rolling(20).mean().replace(0, np.nan)
    df["vol_ratio"] = (vol / df["vol_avg"]).fillna(1.0)
    return df


def ind_from_row(row: pd.Series) -> Dict[str, float]:
    return {
        "price": round(float(row["Close"]), 2),
        "ema20": round(float(row["ema20"]), 2),
        "ema50": round(float(row["ema50"]), 2),
        "rsi": round(float(row["rsi"]), 2),
        "macd": round(float(row["macd"]), 3),
        "macd_sig": round(float(row["macd_sig"]), 3),
        "atr": round(float(row["atr"]), 2),
        "vol_ratio": round(float(row["vol_ratio"]), 2),
    }


def score_setup(ind: Dict[str, float], news_sentiment: str = "NEUTRAL") -> Dict[str, Any]:
    score = 50.0
    reasons = []
    if ind["price"] > ind["ema20"] > ind["ema50"]:
        score += 20
        reasons.append("Uptrend (Price > EMA20 > EMA50)")
    elif ind["price"] > ind["ema50"]:
        score += 8
        reasons.append("Above EMA50")
    else:
        score -= 15
        reasons.append("Below EMA50")

    if 42 <= ind["rsi"] <= 64:
        score += 12
        reasons.append(f"Healthy RSI ({ind['rsi']})")
    elif ind["rsi"] > 72:
        score -= 12
        reasons.append(f"Overbought RSI ({ind['rsi']})")
    elif ind["rsi"] < 35:
        score += 8
        reasons.append(f"Oversold bounce zone ({ind['rsi']})")

    if ind["macd"] > ind["macd_sig"]:
        score += 10
        reasons.append("MACD bullish")
    else:
        score -= 8
        reasons.append("MACD bearish")

    if ind["vol_ratio"] >= 1.2:
        score += 8
        reasons.append(f"Strong vol ({ind['vol_ratio']}x)")

    if news_sentiment == "POSITIVE":
        score += 6
        reasons.append("Positive news catalyst")
    elif news_sentiment == "NEGATIVE":
        score -= 8
        reasons.append("Negative news headwind")

    score = max(0.0, min(100.0, round(score, 1)))
    if score >= 68:
        action = "BUY"
    elif score <= 38:
        action = "SELL"
    else:
        action = "HOLD"

    atr = max(ind["atr"], ind["price"] * 0.015)
    stop_loss = round(ind["price"] - 1.5 * atr, 2)
    target = round(ind["price"] + 3.0 * atr, 2)
    risk = max(ind["price"] - stop_loss, 0.01)
    rr = round((target - ind["price"]) / risk, 2)
    return {
        "action": action,
        "score": score,
        "stop_loss": stop_loss,
        "target": target,
        "risk_reward": rr,
        "reasons": "; ".join(reasons),
    }
