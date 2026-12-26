import yfinance as yf

from services.fees import calc_indian_cnc_fees
from services.indicators import add_indicator_columns, ind_from_row, score_setup


def run_backtest(symbol: str, period: str = "2y", capital: float = 100000.0):
    raw = yf.download(symbol, period=period, interval="1d", progress=False, auto_adjust=True)
    if raw is None or len(raw) < 70:
        return None
    df = add_indicator_columns(raw).iloc[50:]

    cash = capital
    pos = None
    trades = []
    curve = []
    peak = capital
    max_dd = 0.0
    bh_shares = capital / float(df["Close"].iloc[0])

    for ts, row in df.iterrows():
        t = ts.strftime("%Y-%m-%d")
        ind = ind_from_row(row)
        setup = score_setup(ind)
        px = ind["price"]

        if pos:
            exit_reason = None
            if px >= pos["target"]:
                exit_reason = "TARGET_HIT"
            elif px <= pos["stop_loss"]:
                exit_reason = "STOP_LOSS"
            elif setup["action"] == "SELL":
                exit_reason = "SIGNAL_EXIT"
            if exit_reason:
                buy_val = pos["qty"] * pos["entry"]
                sell_val = pos["qty"] * px
                fees = calc_indian_cnc_fees(buy_val, sell_val)
                pnl = round((sell_val - buy_val) - fees, 2)
                cash += sell_val - fees
                trades.append({
                    "entry_date": pos["date"], "exit_date": t, "qty": pos["qty"],
                    "entry": pos["entry"], "exit": px, "fees": fees, "pnl": pnl, "reason": exit_reason,
                })
                pos = None
        elif setup["action"] == "BUY":
            qty = int((cash * 0.95) // px)
            if qty >= 1:
                buy_val = qty * px
                buy_fee = calc_indian_cnc_fees(buy_val, 0.0)
                if cash >= buy_val + buy_fee:
                    cash -= buy_val + buy_fee
                    pos = {"date": t, "qty": qty, "entry": px, "stop_loss": setup["stop_loss"], "target": setup["target"]}

        equity = cash + (pos["qty"] * px if pos else 0.0)
        peak = max(peak, equity)
        max_dd = min(max_dd, ((equity - peak) / peak) * 100 if peak else 0.0)
        curve.append({"time": t, "strategy": round(equity, 2), "buy_hold": round(bh_shares * px, 2)})

    final_eq = curve[-1]["strategy"]
    bh_eq = curve[-1]["buy_hold"]
    wins = [x for x in trades if x["pnl"] > 0]
    losses = [x for x in trades if x["pnl"] <= 0]
    gross_win = sum(x["pnl"] for x in wins)
    gross_loss = abs(sum(x["pnl"] for x in losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)

    return {
        "symbol": symbol,
        "period": period,
        "capital": capital,
        "final_equity": round(final_eq, 2),
        "return_pct": round(((final_eq - capital) / capital) * 100, 2),
        "buy_hold_return_pct": round(((bh_eq - capital) / capital) * 100, 2),
        "trades_count": len(trades),
        "win_rate": round((len(wins) / len(trades)) * 100, 1) if trades else 0.0,
        "max_drawdown_pct": round(max_dd, 2),
        "profit_factor": pf,
        "total_fees": round(sum(x["fees"] for x in trades), 2),
        "inr_1000_equiv": round(1000 * (final_eq / capital), 2),
        "curve": curve,
        "recent_trades": trades[-15:][::-1],
    }


def simulate_what_if(symbol: str, budget: float = 1000.0, sl_mult: float = 1.5, tgt_mult: float = 3.0):
    raw = yf.download(symbol, period="3mo", interval="1d", progress=False, auto_adjust=True)
    if raw is None or len(raw) < 20:
        return None
    df = add_indicator_columns(raw)
    ind = ind_from_row(df.iloc[-1])
    px = ind["price"]
    atr = max(ind["atr"], px * 0.015)
    qty = int(budget // px)
    if qty < 1:
        return {
            "symbol": symbol, "price": px, "budget": budget, "qty": 0,
            "note": f"Share price (₹{px:.2f}) exceeds budget (₹{budget:.2f}). Try an ETF like NIFTYBEES or increase budget.",
        }
    sl = round(px - sl_mult * atr, 2)
    tgt = round(px + tgt_mult * atr, 2)
    buy_val = qty * px
    fees_at_sl = calc_indian_cnc_fees(buy_val, qty * sl)
    fees_at_tgt = calc_indian_cnc_fees(buy_val, qty * tgt)
    net_loss = round((qty * (sl - px)) - fees_at_sl, 2)
    net_gain = round((qty * (tgt - px)) - fees_at_tgt, 2)
    return {
        "symbol": symbol, "price": px, "budget": budget, "qty": qty,
        "invested": round(buy_val, 2), "unused_cash": round(budget - buy_val, 2),
        "stop_loss": sl, "target": tgt, "atr": atr,
        "fees_at_target": fees_at_tgt, "fees_at_sl": fees_at_sl,
        "net_profit_if_target": net_gain, "net_loss_if_sl": net_loss,
        "fee_drag_pct": round((fees_at_tgt / buy_val) * 100, 2),
    }
