
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from threading import Lock
from copy import deepcopy
import time
import logging

import numpy as np
import pandas as pd
import yfinance as yf


# =====================================================
# FOREX AI PRO V4.2 - CONFIGURATION
# =====================================================

PRODUCT_NAME = "FOREX AI PRO V4.2"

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
EARLY_TIMEFRAME = "5m"

PERIOD = "5d"
EARLY_PERIOD = "5d"

MIN_SCORE = 4
RISK_REWARD = 2.0

EARLY_ALERT_MINUTES = 10
EARLY_ALERT_WINDOW_MINUTES = 2

LAGOS = ZoneInfo("Africa/Lagos")
NEW_YORK = ZoneInfo("America/New_York")

SCAN_CACHE_SECONDS = 60
RATE_LIMIT_COOLDOWN_SECONDS = 180

logger = logging.getLogger("forex_ai_scanner")

_cache_lock = Lock()
_scan_lock = Lock()

_cached_response = None
_cached_at = 0.0
_rate_limited_until = 0.0


# =====================================================
# TIME AND MARKET HOURS
# =====================================================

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


def next_15m_boundary(now=None):
    now = now or datetime.now(timezone.utc)
    now = now.astimezone(timezone.utc)

    minute = (now.minute // 15 + 1) * 15

    boundary = now.replace(second=0, microsecond=0)

    if minute >= 60:
        boundary = boundary.replace(minute=0) + timedelta(hours=1)
    else:
        boundary = boundary.replace(minute=minute)

    return boundary


def timestamp_utc(value):
    candle_time = pd.Timestamp(value)

    if candle_time.tzinfo is None:
        candle_time = candle_time.tz_localize("UTC")
    else:
        candle_time = candle_time.tz_convert("UTC")

    return candle_time.to_pydatetime()


# =====================================================
# YAHOO FINANCE DATA EXTRACTION
# =====================================================

def extract_ticker_frame(downloaded, ticker):

    if downloaded is None or downloaded.empty:
        return None

    if not isinstance(downloaded.columns, pd.MultiIndex):

        required = {"Open", "High", "Low", "Close"}

        if required.issubset(set(downloaded.columns)):
            return downloaded.copy()

        return None

    for level in range(downloaded.columns.nlevels):

        try:
            level_values = downloaded.columns.get_level_values(level)

            if ticker not in level_values:
                continue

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

        except (KeyError, ValueError, TypeError):
            continue

    return None


def clean_ohlc(frame):

    if frame is None or frame.empty:
        return None

    required = ["Open", "High", "Low", "Close"]

    if not all(column in frame.columns for column in required):
        return None

    result = frame[required].copy()

    for column in required:
        result[column] = pd.to_numeric(
            result[column],
            errors="coerce"
        )

    result = result.replace(
        [np.inf, -np.inf],
        np.nan
    ).dropna()

    result = result[
        (result["High"] >= result["Low"])
        & (result["Open"] > 0)
        & (result["Close"] > 0)
        & (result["High"] > 0)
        & (result["Low"] > 0)
    ]

    return result if not result.empty else None


# =====================================================
# TECHNICAL INDICATORS
# =====================================================

def calculate_indicators(frame):

    df = frame.copy()

    close = df["Close"]
    high = df["High"]
    low = df["Low"]

    # EMA
    df["EMA20"] = close.ewm(
        span=20,
        adjust=False
    ).mean()

    df["EMA50"] = close.ewm(
        span=50,
        adjust=False
    ).mean()

    # RSI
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

    # MACD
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

    # ATR
    previous_close = close.shift(1)

    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs()
        ],
        axis=1
    ).max(axis=1)

    df["ATR"] = true_range.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    # ADX
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (up_move > down_move) & (up_move > 0),
            up_move,
            0
        ),
        index=df.index
    )

    minus_dm = pd.Series(
        np.where(
            (down_move > up_move) & (down_move > 0),
            down_move,
            0
        ),
        index=df.index
    )

    plus_di = (
        100 * plus_dm.ewm(
            alpha=1 / 14,
            adjust=False
        ).mean()
        / df["ATR"].replace(0, np.nan)
    )

    minus_di = (
        100 * minus_dm.ewm(
            alpha=1 / 14,
            adjust=False
        ).mean()
        / df["ATR"].replace(0, np.nan)
    )

    dx = (
        100 * (plus_di - minus_di).abs()
        / (plus_di + minus_di).replace(0, np.nan)
    )

    df["ADX"] = dx.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    return df


# =====================================================
# SIGNAL SCORING
# =====================================================

def score_latest_candle(df):

    df = df.replace(
        [np.inf, -np.inf],
        np.nan
    ).dropna()

    if len(df) < 3:
        raise ValueError("Insufficient indicator history")

    # Latest completed candle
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
        raise ValueError("Invalid indicator values")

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

    candle_time = timestamp_utc(df.index[-2])

    recent = df.iloc[-12:-2]

    if recent.empty:
        raise ValueError("Insufficient recent candle history")

    return {
        "price": price,
        "ema20": ema20,
        "ema50": ema50,
        "rsi": rsi,
        "atr": atr,
        "adx": adx,
        "buy": buy,
        "sell": sell,
        "candle_time": candle_time,
        "recent_low": float(recent["Low"].min()),
        "recent_high": float(recent["High"].max())
    }


# =====================================================
# ENTRY, STOP LOSS AND TAKE PROFIT
# =====================================================

def make_levels(pair, direction, values):

    price = values["price"]
    atr = values["atr"]

    if direction == "BUY":

        stop = min(
            price - 1.5 * atr,
            values["recent_low"] - 0.1 * atr
        )

        risk = price - stop
        target = price + risk * RISK_REWARD

    elif direction == "SELL":

        stop = max(
            price + 1.5 * atr,
            values["recent_high"] + 0.1 * atr
        )

        risk = stop - price
        target = price - risk * RISK_REWARD

    else:
        return None, None, None

    if risk <= 0:
        return None, None, None

    digits = get_digits(pair)

    return (
        round(price, digits),
        round(stop, digits),
        round(target, digits)
    )


# =====================================================
# MAIN 15-MINUTE ANALYSIS
# =====================================================

def analyze_pair(pair, ticker, raw=None):

    if raw is None:
        downloaded = yf.download(
            ticker,
            period=PERIOD,
            interval=TIMEFRAME,
            progress=False,
            auto_adjust=False,
            threads=False
        )

        raw = extract_ticker_frame(downloaded, ticker)

    raw = clean_ohlc(raw)

    if raw is None:
        raise ValueError("No usable OHLC market data returned")

    if len(raw) < 70:
        raise ValueError(
            f"Insufficient candles: {len(raw)}"
        )

    values = score_latest_candle(
        calculate_indicators(raw)
    )

    buy = values["buy"]
    sell = values["sell"]

    market_open = is_forex_market_open()

    direction = "WAIT"

    if market_open:

        if buy >= MIN_SCORE and buy > sell:
            direction = "BUY"

        elif sell >= MIN_SCORE and sell > buy:
            direction = "SELL"

    candle_time = values["candle_time"]

    entry_time = candle_time + timedelta(minutes=15)

    entry_time_lagos = entry_time.astimezone(LAGOS)

    entry, stop, target = make_levels(
        pair,
        direction,
        values
    )

    digits = get_digits(pair)

    return {
        "pair": pair,
        "ticker": ticker,
        "direction": direction,
        "status": (
            "CONFIRMED"
            if direction in ("BUY", "SELL")
            else "WAITING"
        ),
        "confirmed": direction in ("BUY", "SELL"),
        "price": round(values["price"], digits),
        "buy_score": buy,
        "sell_score": sell,
        "confluence": f"{max(buy, sell)}/5",
        "confidence_score": int(
            round(max(buy, sell) / 5 * 100)
        ),
        "confidence_label": "indicator confluence, not win probability",
        "rsi": round(values["rsi"], 2),
        "entry_time_utc": entry_time.isoformat(),
        "entry_time_local": entry_time_lagos.strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "atr": round(values["atr"], digits),
        "entry": entry,
        "stop_loss": stop,
        "take_profit": target,
        "timeframe": TIMEFRAME,
        "candle_time_utc": candle_time.isoformat(),
        "market_open": market_open,
        "data_source": "Yahoo Finance (indicative; may be delayed)",
        "data_status": "OK"
    }


# =====================================================
# 5-MINUTE EARLY MONITOR
# =====================================================

def analyze_early_pair(pair, ticker, raw, now_utc):

    raw = clean_ohlc(raw)

    if raw is None or len(raw) < 70:
        raise ValueError(
            "Insufficient 5-minute candles for early monitoring"
        )

    values = score_latest_candle(
        calculate_indicators(raw)
    )

    buy = values["buy"]
    sell = values["sell"]

    direction = "WAIT"

    if is_forex_market_open():

        if buy >= MIN_SCORE and buy > sell:
            direction = "BUY"

        elif sell >= MIN_SCORE and sell > buy:
            direction = "SELL"

    next_entry = next_15m_boundary(now_utc)

    minutes_until_entry = (
        next_entry - now_utc
    ).total_seconds() / 60.0

    in_alert_window = (
        EARLY_ALERT_MINUTES - EARLY_ALERT_WINDOW_MINUTES
        <= minutes_until_entry
        <= EARLY_ALERT_MINUTES + EARLY_ALERT_WINDOW_MINUTES
    )

    if direction == "WAIT" or not in_alert_window:
        return None

    entry, stop, target = make_levels(
        pair,
        direction,
        values
    )

    if entry is None:
        return None

    digits = get_digits(pair)

    next_entry_local = next_entry.astimezone(LAGOS)

    return {
        "pair": pair,
        "ticker": ticker,
        "direction": direction,
        "status": "EARLY_ENTRY",
        "confirmed": False,
        "warning": (
            "Early setup only. Recheck the market before entering; "
            "the expected move and timing are not guaranteed."
        ),
        "price": round(values["price"], digits),
        "buy_score": buy,
        "sell_score": sell,
        "confluence": f"{max(buy, sell)}/5",
        "rsi": round(values["rsi"], 2),
        "entry": entry,
        "stop_loss": stop,
        "take_profit": target,
        "timeframe": TIMEFRAME,
        "expected_entry_time_utc": next_entry.isoformat(),
        "expected_entry_time_local": next_entry_local.strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "minutes_until_expected_entry": round(
            minutes_until_entry, 1
        ),
        "monitor_timeframe": EARLY_TIMEFRAME,
        "main_timeframe": TIMEFRAME,
        "data_source": "Yahoo Finance (indicative; may be delayed)"
    }


# =====================================================
# RESPONSE HELPERS
# =====================================================

def error_response(message, error_type="market_data_error"):

    now_utc = datetime.now(timezone.utc)
    market_open = is_forex_market_open()

    return {
        "product": PRODUCT_NAME,
        "generated_at": now_utc.isoformat(),
        "generated_at_local": now_utc.astimezone(LAGOS).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "timeframe": TIMEFRAME,
        "early_timeframe": EARLY_TIMEFRAME,
        "market_open": market_open,
        "market_status": "OPEN" if market_open else "CLOSED",
        "data_source": "Yahoo Finance (indicative; may be delayed)",
        "results": [],
        "early_signals": [],
        "early_monitor_status": "UNAVAILABLE",
        "errors": [{
            "pair": "ALL",
            "error": message,
            "error_type": error_type
        }],
        "best_opportunity": None,
        "execution_enabled": False,
        "mode": "ANALYSIS ONLY",
        "data_status": "UNAVAILABLE",
        "pairs_received": 0,
        "pairs_requested": len(PAIRS),
        "early_signal_count": 0,
        "cache_hit": False,
        "cache_age_seconds": 0,
        "message": (
            "No current signals: market data is unavailable. "
            "This is not a WAIT signal."
        )
    }


# =====================================================
# INTERNAL SCAN IMPLEMENTATION
# =====================================================

def _perform_scan():

    global _rate_limited_until

    tickers = list(PAIRS.values())

    now_utc = datetime.now(timezone.utc)

    # -----------------------------------------
    # MAIN 15-MINUTE DATA
    # -----------------------------------------

    try:
        downloaded = yf.download(
            tickers=tickers,
            period=PERIOD,
            interval=TIMEFRAME,
            group_by="ticker",
            progress=False,
            auto_adjust=False,
            threads=False
        )

        if downloaded is None or downloaded.empty:
            raise ValueError(
                "Yahoo Finance returned an empty batch response"
            )

    except Exception as exc:

        message = str(exc).lower()

        if (
            "rate" in message
            or "too many requests" in message
            or "429" in message
        ):
            with _cache_lock:
                _rate_limited_until = (
                    time.monotonic()
                    + RATE_LIMIT_COOLDOWN_SECONDS
                )

            return error_response(
                "Yahoo Finance is rate-limiting requests. "
                "The scanner has paused requests temporarily.",
                "rate_limit"
            )

        return error_response(
            f"Batch market-data download failed: {exc}"
        )

    results = []
    errors = []

    # -----------------------------------------
    # ANALYZE MAIN PAIRS
    # -----------------------------------------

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
            errors.append({
                "pair": pair,
                "error": str(exc)
            })

    # -----------------------------------------
    # EARLY 5-MINUTE DATA
    # -----------------------------------------

    early_signals = []
    early_monitor_status = "ACTIVE"

    try:
        early_downloaded = yf.download(
            tickers=tickers,
            period=EARLY_PERIOD,
            interval=EARLY_TIMEFRAME,
            group_by="ticker",
            progress=False,
            auto_adjust=False,
            threads=False
        )

        if early_downloaded is None or early_downloaded.empty:
            raise ValueError(
                "No 5-minute market data returned"
            )

        for pair, ticker in PAIRS.items():

            try:
                early_frame = extract_ticker_frame(
                    early_downloaded,
                    ticker
                )

                if early_frame is None:
                    continue

                early = analyze_early_pair(
                    pair,
                    ticker,
                    early_frame,
                    now_utc
                )

                if early is not None:
                    early_signals.append(early)

            except Exception as exc:
                errors.append({
                    "pair": pair,
                    "error": f"Early monitor: {exc}"
                })

    except Exception as exc:
        early_monitor_status = "UNAVAILABLE"

        errors.append({
            "pair": "EARLY MONITOR",
            "error": str(exc)
        })

    # -----------------------------------------
    # SORT RESULTS
    # -----------------------------------------

    results.sort(
        key=lambda row: (
            row["direction"] != "WAIT",
            max(row["buy_score"], row["sell_score"])
        ),
        reverse=True
    )

    candidates = [
        row for row in results
        if row["direction"] in ("BUY", "SELL")
    ]

    market_open = is_forex_market_open()

    response = {
        "product": PRODUCT_NAME,
        "generated_at": now_utc.isoformat(),
        "generated_at_local": now_utc.astimezone(LAGOS).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "timeframe": TIMEFRAME,
        "early_timeframe": EARLY_TIMEFRAME,
        "early_alert_target_minutes": EARLY_ALERT_MINUTES,
        "market_open": market_open,
        "market_status": "OPEN" if market_open else "CLOSED",
        "data_source": "Yahoo Finance (indicative; may be delayed)",
        "results": results,
        "early_signals": early_signals,
        "early_monitor_status": early_monitor_status,
        "errors": errors,
        "best_opportunity": candidates[0] if candidates else None,
        "execution_enabled": False,
        "mode": "ANALYSIS ONLY",
        "data_status": (
            "OK"
            if len(results) == len(PAIRS)
            else "PARTIAL" if results else "UNAVAILABLE"
        ),
        "cache_hit": False,
        "cache_age_seconds": 0,
        "pairs_received": len(results),
        "pairs_requested": len(PAIRS),
        "early_signal_count": len(early_signals),
        "early_signal_note": (
            "Early alerts are provisional forecasts, not guaranteed "
            "price moves or confirmed trade entries."
        )
    }

    if not results:
        response["message"] = (
            "No current signals: no usable market data was received. "
            "This is not the same as a WAIT signal."
        )

    return response


# =====================================================
# SCAN ALL 14 FOREX PAIRS
# =====================================================

def scan_all(force=False):

    global _cached_response
    global _cached_at
    global _rate_limited_until

    now_mono = time.monotonic()

    # -----------------------------------------
    # CACHE CHECK
    # -----------------------------------------

    with _cache_lock:

        if (
            not force
            and _cached_response is not None
            and now_mono - _cached_at < SCAN_CACHE_SECONDS
        ):
            response = deepcopy(_cached_response)

            response["cache_hit"] = True
            response["cache_age_seconds"] = round(
                now_mono - _cached_at, 1
            )

            return response

        if now_mono < _rate_limited_until:
            remaining = int(
                _rate_limited_until - now_mono
            )

            return error_response(
                f"Yahoo Finance rate-limit cooldown. "
                f"Try again in about {remaining} seconds.",
                "rate_limit_cooldown"
            )

    # -----------------------------------------
    # PREVENT OVERLAPPING DOWNLOADS
    # -----------------------------------------

    if not _scan_lock.acquire(blocking=False):
        with _cache_lock:
            if _cached_response is not None:
                response = deepcopy(_cached_response)
                response["cache_hit"] = True
                response["scan_in_progress"] = True
                return response

        return error_response(
            "A market scan is already running. Please try again.",
            "scan_in_progress"
        )

    try:
        response = _perform_scan()

        if response.get("data_status") != "UNAVAILABLE":
            with _cache_lock:
                _cached_response = deepcopy(response)
                _cached_at = time.monotonic()
                _rate_limited_until = 0.0

        return response

    except Exception as exc:
        logger.exception("Unexpected scanner failure")

        return error_response(
            str(exc),
            "scanner_error"
        )

    finally:
        _scan_lock.release()
