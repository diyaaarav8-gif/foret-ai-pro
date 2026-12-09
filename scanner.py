from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from threading import Lock
from copy import deepcopy
import time

import numpy as np
import pandas as pd
import yfinance as yf


# ==========================================
# FOREX AI PRO V4.1 - CONFIGURATION
# ==========================================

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

LAGOS = ZoneInfo("Africa/Lagos")
NEW_YORK = ZoneInfo("America/New_York")

# Reduce Yahoo Finance requests
SCAN_CACHE_SECONDS = 60
RATE_LIMIT_COOLDOWN_SECONDS = 180

_cache_lock = Lock()
_cached_response = None
_cached_at = 0.0
_rate_limited_until = 0.0


# ==========================================
# TIME AND MARKET HOURS
# ==========================================

def is_forex_market_open():
    now_ny = datetime.now(timezone.utc).astimezone(NEW_YORK)
    weekday = now_ny.weekday()
    hour = now_ny.hour

    if weekday == 5:
        return False

    if weekday == 6:
        return hour >= 17

    if weekday == 4:
        return hour < 17

    return True


def get_digits(pair):
    return 3 if "JPY" in pair else 5


# ==========================================
# YAHOO DATA EXTRACTION
# ==========================================

def extract_ticker_frame(downloaded, ticker):

    if downloaded is None or downloaded.empty:
        return None

    if not isinstance(downloaded.columns, pd.MultiIndex):
        required = {"Open", "High", "Low", "Close"}

        return (
            downloaded.copy()
            if required.issubset(downloaded.columns)
            else None
        )

    for level in range(downloaded.columns.nlevels):

        try:
            level_values = downloaded.columns.get_level_values(level)

            if ticker in level_values:

                frame = downloaded.xs(
                    ticker,
                    axis=1,
                    level=level,
                    drop_level=True
                )

                if isinstance(frame.columns, pd.MultiIndex):
                    frame.columns = frame.columns.get_level_values(-1)

                required = {"Open", "High", "Low", "Close"}

                if required.issubset(set(frame.columns)):
                    return frame.copy()

        except (KeyError, ValueError):
            continue

    return None


def clean_ohlc(frame):

    if frame is None or frame.empty:
        return None

    required = ["Open", "High", "Low", "Close"]

    if not all(col in frame.columns for col in required):
        return None

    result = frame[required].copy()

    for col in required:
        result[col] = pd.to_numeric(
            result[col],
            errors="coerce"
        )

    result = result.replace(
        [np.inf, -np.inf],
        np.nan
    ).dropna()

    return result if not result.empty else None


# ==========================================
# TECHNICAL INDICATORS
# ==========================================

def calculate_indicators(frame):

    df = frame.copy()

    close = df["Close"]
    high = df["High"]
    low = df["Low"]

    df["EMA20"] = close.ewm(
        span=20,
        adjust=False
    ).mean()

    df["EMA50"] = close.ewm(
        span=50,
        adjust=False
    ).mean()

    delta = close.diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    avg_loss = loss.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)

    df["RSI"] = 100 - (100 / (1 + rs))

    ema12 = close.ewm(
        span=12,
        adjust=False
    ).mean()

    ema26 = close.ewm(
        span=26,
        adjust=False
    ).mean()

    df["MACD"] = ema12 - ema26

    df["MACD_SIGNAL"] = df["MACD"].ewm(
        span=9,
        adjust=False
    ).mean()

    previous_close = close.shift(1)

    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    df["ATR"] = true_range.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (up_move > down_move) & (up_move > 0),
            up_move,
            0
        ),
        index=df.index,
    )

    minus_dm = pd.Series(
        np.where(
            (down_move > up_move) & (down_move > 0),
            down_move,
            0
        ),
        index=df.index,
    )

    plus_di = (
        100
        * plus_dm.ewm(
            alpha=1 / 14,
            adjust=False
        ).mean()
        / df["ATR"].replace(0, np.nan)
    )

    minus_di = (
        100
        * minus_dm.ewm(
            alpha=1 / 14,
            adjust=False
        ).mean()
        / df["ATR"].replace(0, np.nan)
    )

    dx = (
        100
        * (plus_di - minus_di).abs()
        / (plus_di + minus_di).replace(0, np.nan)
    )

    df["ADX"] = dx.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    return df


# ==========================================
# ANALYZE ONE FOREX PAIR
# ==========================================

def analyze_pair(pair, ticker, raw=None):

    if raw is None:

        raw = yf.download(
            ticker,
            period=PERIOD,
            interval=TIMEFRAME,
            progress=False,
            auto_adjust=False,
            threads=False,
        )

        raw = extract_ticker_frame(raw, ticker)

    raw = clean_ohlc(raw)

    if raw is None:
        raise ValueError(
            "No usable OHLC market data returned"
        )

    if len(raw) < 70:
        raise ValueError(
            f"Insufficient candles: {len(raw)}"
        )

    df = calculate_indicators(raw)

    df = df.replace(
        [np.inf, -np.inf],
        np.nan
    ).dropna()

    if len(df) < 3:
        raise ValueError(
            "Insufficient indicator history"
        )

    # Last completed candle
    current = df.iloc[-2]

    price = float(current["Close"])
    ema20 = float(current["EMA20"])
    ema50 = float(current["EMA50"])
    rsi = float(current["RSI"])
    macd = float(current["MACD"])
    macd_signal = float(current["MACD_SIGNAL"])
    atr = float(current["ATR"])
    adx = float(current["ADX"])

    values = [
        price,
        ema20,
        ema50,
        rsi,
        macd,
        macd_signal,
        atr,
        adx
    ]

    if not np.isfinite(values).all() or atr <= 0:
        raise ValueError(
            "Invalid indicator values"
        )

    buy = 0
    sell = 0

    if ema20 > ema50:
        buy += 1

    elif ema20 < ema50:
        sell += 1

    if price > ema20:
        buy += 1

    elif price < ema20:
        sell += 1

    if 50 < rsi < 68:
        buy += 1

    if 32 < rsi < 50:
        sell += 1

    if macd > macd_signal:
        buy += 1

    elif macd < macd_signal:
        sell += 1

    if adx > 20 and ema20 > ema50:
        buy += 1

    if adx > 20 and ema20 < ema50:
        sell += 1

    market_open = is_forex_market_open()

    direction = "WAIT"

    if market_open:

        if buy >= MIN_SCORE and buy > sell:
            direction = "BUY"

        elif sell >= MIN_SCORE and sell > buy:
            direction = "SELL"

    candle_time = pd.Timestamp(df.index[-2])

    if candle_time.tzinfo is None:
        candle_time = candle_time.tz_localize("UTC")

    else:
        candle_time = candle_time.tz_convert("UTC")

    entry_time = candle_time + timedelta(minutes=15)

    entry_time_lagos = (
        entry_time.to_pydatetime().astimezone(LAGOS)
    )

    entry = stop = target = None

    digits = get_digits(pair)

    if direction in ("BUY", "SELL"):

        recent = df.iloc[-12:-2]

        entry = price

        if direction == "BUY":

            stop = min(
                price - 1.5 * atr,
                float(recent["Low"].min()) - 0.1 * atr,
            )

            risk = price - stop

            target = price + risk * RISK_REWARD

        else:

            stop = max(
                price + 1.5 * atr,
                float(recent["High"].max()) + 0.1 * atr,
            )

            risk = stop - price

            target = price - risk * RISK_REWARD

    return {

        "pair": pair,

        "ticker": ticker,

        "direction": direction,

        "price": round(price, digits),

        "buy_score": buy,

        "sell_score": sell,

        "confluence": f"{max(buy, sell)}/5",

        "confidence_score": int(
            round(max(buy, sell) / 5 * 100)
        ),

        "confidence_label":
            "indicator confluence, not win probability",

        "rsi": round(rsi, 2),

        "entry_time_utc": entry_time.isoformat(),

        "entry_time_local":
            entry_time_lagos.strftime(
                "%Y-%m-%d %H:%M:%S"
            ),

        "atr": round(atr, digits),

        "entry": (
            round(entry, digits)
            if entry is not None
            else None
        ),

        "stop_loss": (
            round(stop, digits)
            if stop is not None
            else None
        ),

        "take_profit": (
            round(target, digits)
            if target is not None
            else None
        ),

        "timeframe": TIMEFRAME,

        "candle_time_utc": candle_time.isoformat(),

        "market_open": market_open,

        "data_source":
            "Yahoo Finance (indicative; may be delayed)",

        "data_status": "OK",
    }


# ==========================================
# RESPONSE HELPERS
# ==========================================

def error_response(
    message,
    error_type="market_data_error"
):

    now_utc = datetime.now(timezone.utc)

    market_open = is_forex_market_open()

    return {

        "product": "FOREX AI PRO V4.1",

        "generated_at": now_utc.isoformat(),

        "generated_at_local":
            now_utc.astimezone(LAGOS).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),

        "timeframe": TIMEFRAME,

        "market_open": market_open,

        "market_status":
            "OPEN" if market_open else "CLOSED",

        "data_source":
            "Yahoo Finance (indicative; may be delayed)",

        "results": [],

        "errors": [
            {
                "pair": "ALL",
                "error": message,
                "error_type": error_type
            }
        ],

        "best_opportunity": None,

        "execution_enabled": False,

        "mode": "ANALYSIS ONLY",

        "data_status": "UNAVAILABLE",

        "message":
            "No current signals: market data is unavailable. "
            "This is not a WAIT signal.",
    }


# ==========================================
# SCAN ALL FOREX PAIRS
# ==========================================

def scan_all(force=False):

    global _cached_response
    global _cached_at
    global _rate_limited_until

    now_mono = time.monotonic()

    with _cache_lock:

        if (
            not force
            and _cached_response is not None
            and now_mono - _cached_at < SCAN_CACHE_SECONDS
        ):

            response = deepcopy(_cached_response)

            response["cache_hit"] = True

            response["cache_age_seconds"] = round(
                now_mono - _cached_at,
                1
            )

            return response

        if now_mono < _rate_limited_until:

            remaining = int(
                _rate_limited_until - now_mono
            )

            return error_response(
                f"Yahoo Finance rate-limit cooldown. "
                f"Try again in about {remaining} seconds.",
                "rate_limit_cooldown",
            )

    tickers = list(PAIRS.values())

    try:

        downloaded = yf.download(

            tickers=tickers,

            period=PERIOD,

            interval=TIMEFRAME,

            group_by="ticker",

            progress=False,

            auto_adjust=False,

            threads=False,
        )

        if downloaded is None or downloaded.empty:

            raise ValueError(
                "Yahoo Finance returned an empty batch response"
            )

    except Exception as exc:

        message = str(exc)

        lower_message = message.lower()

        if (
            "rate" in lower_message
            or "too many requests" in lower_message
            or "429" in lower_message
        ):

            with _cache_lock:

                _rate_limited_until = (
                    time.monotonic()
                    + RATE_LIMIT_COOLDOWN_SECONDS
                )

            return error_response(

                "Yahoo Finance is rate-limiting requests. "
                "The scanner has paused requests temporarily "
                "to avoid making the block worse.",

                "rate_limit",
            )

        return error_response(
            f"Batch market-data download failed: {message}"
        )

    results = []

    errors = []

    for pair, ticker in PAIRS.items():

        try:

            pair_frame = extract_ticker_frame(
                downloaded,
                ticker
            )

            if pair_frame is None:

                raise ValueError(
                    "Ticker missing from Yahoo batch response"
                )

            result = analyze_pair(
                pair,
                ticker,
                raw=pair_frame
            )

            results.append(result)

        except Exception as exc:

            errors.append(
                {
                    "pair": pair,
                    "error": str(exc)
                }
            )

    results.sort(

        key=lambda row: (

            row["direction"] != "WAIT",

            max(
                row["buy_score"],
                row["sell_score"]
            ),

        ),

        reverse=True,
    )

    candidates = [

        row for row in results

        if row["direction"] in ("BUY", "SELL")

    ]

    now_utc = datetime.now(timezone.utc)

    response = {

        "product": "FOREX AI PRO V4.1",

        "generated_at": now_utc.isoformat(),

        "generated_at_local":
            now_utc.astimezone(LAGOS).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),

        "timeframe": TIMEFRAME,

        "market_open": is_forex_market_open(),

        "market_status":
            "OPEN" if is_forex_market_open() else "CLOSED",

        "data_source":
            "Yahoo Finance (indicative; may be delayed)",

        "results": results,

        "errors": errors,

        "best_opportunity":
            candidates[0] if candidates else None,

        "execution_enabled": False,

        "mode": "ANALYSIS ONLY",

        "data_status":
            "OK" if results else "UNAVAILABLE",

        "cache_hit": False,

        "cache_age_seconds": 0,

        "pairs_received": len(results),

        "pairs_requested": len(PAIRS),
    }

    if not results:

        response["message"] = (

            "No current signals: no usable market data was received. "

            "This is not the same as a WAIT signal."

        )

    with _cache_lock:

        _cached_response = deepcopy(response)

        _cached_at = time.monotonic()

        _rate_limited_until = 0.0

    return response
