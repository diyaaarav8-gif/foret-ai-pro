from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import yfinance as yf

PAIRS = {
    "EUR/USD": "EURUSD=X",
    "GBP/USD": "GBPUSD=X",
    "USD/JPY": "USDJPY=X",
    "USD/CHF": "USDCHF=X",
    "USD/CAD": "USDCAD=X",
    "AUD/USD": "AUDUSD=X",
    "EUR/GBP": "EURGBP=X",
    "EUR/JPY": "EURJPY=X",
    "GBP/JPY": "GBPJPY=X",
    "AUD/JPY": "AUDJPY=X",
    "NZD/JPY": "NZDJPY=X",
    "EUR/CHF": "EURCHF=X",
    "GBP/CHF": "GBPCHF=X",
    "EUR/AUD": "EURAUD=X",
}

TIMEFRAME = "15m"
PERIOD = "5d"
MIN_SCORE = 4
RISK_REWARD = 2.0

def _flatten_columns(frame):
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    return frame

def calculate_indicators(frame):
    df = frame.copy()
    close, high, low = df["Close"], df["High"], df["Low"]

    df["EMA20"] = close.ewm(span=20, adjust=False).mean()
    df["EMA50"] = close.ewm(span=50, adjust=False).mean()

    delta = close.diff()
    gain, loss = delta.clip(lower=0), -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["RSI"] = 100 - (100 / (1 + rs))

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["MACD"] = ema12 - ema26
    df["MACD_SIGNAL"] = df["MACD"].ewm(span=9, adjust=False).mean()

    previous_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - previous_close).abs(),
        (low - previous_close).abs()
    ], axis=1).max(axis=1)
    df["ATR"] = tr.ewm(alpha=1/14, adjust=False).mean()

    up_move, down_move = high.diff(), -low.diff()
    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0),
        index=df.index
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0),
        index=df.index
    )
    plus_di = 100 * plus_dm.ewm(alpha=1/14, adjust=False).mean() / df["ATR"].replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=1/14, adjust=False).mean() / df["ATR"].replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    df["ADX"] = dx.ewm(alpha=1/14, adjust=False).mean()
    return df

def analyze_pair(pair, ticker):
    raw = yf.download(
        ticker, period=PERIOD, interval=TIMEFRAME,
        progress=False, auto_adjust=False, threads=False
    )
    if raw is None or raw.empty:
        raise ValueError("No market data returned")

    raw = _flatten_columns(raw)
    required = ["Open", "High", "Low", "Close"]
    raw = raw[required].apply(pd.to_numeric, errors="coerce").dropna()
    if len(raw) < 70:
        raise ValueError(f"Insufficient candles ({len(raw)})")

    df = calculate_indicators(raw).dropna()
    if len(df) < 3:
        raise ValueError("Insufficient indicator history")

    # Use the last completed candle, not the still-forming candle.
    current = df.iloc[-2]
    price = float(current["Close"])
    ema20, ema50 = float(current["EMA20"]), float(current["EMA50"])
    rsi, macd = float(current["RSI"]), float(current["MACD"])
    macd_signal, atr, adx = (
        float(current["MACD_SIGNAL"]), float(current["ATR"]), float(current["ADX"])
    )
    if not np.isfinite([price, ema20, ema50, rsi, macd, macd_signal, atr, adx]).all() or atr <= 0:
        raise ValueError("Invalid indicator values")

    buy = sell = 0
    if ema20 > ema50: buy += 1
    if ema20 < ema50: sell += 1
    if price > ema20: buy += 1
    if price < ema20: sell += 1
    if 50 < rsi < 68: buy += 1
    if 32 < rsi < 50: sell += 1
    if macd > macd_signal: buy += 1
    if macd < macd_signal: sell += 1
    if adx > 20 and ema20 > ema50: buy += 1
    if adx > 20 and ema20 < ema50: sell += 1

    direction = "WAIT"
    if buy >= MIN_SCORE and buy > sell:
        direction = "BUY"
    elif sell >= MIN_SCORE and sell > buy:
        direction = "SELL"

    entry = stop = target = None
    if direction in ("BUY", "SELL"):
        recent = df.iloc[-12:-2]
        if direction == "BUY":
            stop = min(price - 1.5 * atr, float(recent["Low"].min()) - 0.1 * atr)
            risk = price - stop
            target = price + risk * RISK_REWARD
        else:
            stop = max(price + 1.5 * atr, float(recent["High"].max()) + 0.1 * atr)
            risk = stop - price
            target = price - risk * RISK_REWARD
        entry = price

            entry_time = pd.Timestamp(df.index[-2]) + pd.Timedelta(minutes=15)

        if entry_time.tzinfo is None:
            entry_time = entry_time.tz_localize("UTC")

        entry_time_lagos = entry_time.tz_convert("Africa/Lagos")
    return {
        "pair": pair,
        "ticker": ticker,
        "direction": direction,
        "price": round(price, digits),
        "buy_score": buy,
        "sell_score": sell,
        "confluence": f"{max(buy, sell)}/5",
        "confidence_score": int(round(max(buy, sell) / 5 * 100)),
        "confidence_label": "indicator confluence, not win probability",
        "rsi": round(rsi, 2),
                    "entry_time_utc": entry_time.isoformat(),
            "entry_time_local": entry_time_lagos.strftime("%Y-%m-%d %H:%M:%S"),
        "atr": round(atr, digits),
        "entry": round(entry, digits) if entry is not None else None,
        "stop_loss": round(stop, digits) if stop is not None else None,
        "take_profit": round(target, digits) if target is not None else None,
        "timeframe": TIMEFRAME,
        "candle_time_utc": str(df.index[-2]),
        "data_source": "Yahoo Finance (indicative; may be delayed)",
    }

def scan_all():
    results, errors = [], []
    for pair, ticker in PAIRS.items():
        try:
            results.append(analyze_pair(pair, ticker))
        except Exception as exc:
            errors.append({"pair": pair, "error": str(exc)})
    results.sort(
        key=lambda row: (row["direction"] != "WAIT", max(row["buy_score"], row["sell_score"])),
        reverse=True
    )
    candidates = [row for row in results if row["direction"] in ("BUY", "SELL")]
    return {
        "product": "FOREX AI PRO V3.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timeframe": TIMEFRAME,
        "data_source": "Yahoo Finance (indicative; may be delayed)",
        "results": results,
        "errors": errors,
        "best_opportunity": candidates[0] if candidates else None,
        "execution_enabled": False,
        "mode": "ANALYSIS ONLY",
    }
