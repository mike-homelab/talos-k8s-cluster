def calc_indian_cnc_fees(buy_value: float, sell_value: float) -> float:
    """Realistic Zerodha equity delivery (CNC) charges: STT + stamp + exch + SEBI + GST + DP."""
    turnover = buy_value + sell_value
    stt = turnover * 0.001
    stamp = buy_value * 0.00015
    exch = turnover * 0.0000325
    sebi = turnover * 0.000001
    gst = (exch + sebi) * 0.18
    dp = 15.93 if sell_value > 0 else 0.0
    return round(stt + stamp + exch + sebi + gst + dp, 2)
