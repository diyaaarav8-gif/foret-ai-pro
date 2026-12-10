
import copy
import logging
import threading
import time

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf


APP_VERSION = "4.2.1"

TIMEFRAME = "15m"
EARLY_TIMEFRAME = "5m"

PAIRS = [
    "EURUSD=X",
    "GBPUSD=X",
    "USDJPY=X",
    "USDCHF=X",
    "USDCAD=X",
    "AUDUSD=X",
    "NZDUSD=X",
    "EURGBP=X",
    "EURJPY=X",
    "GBPJPY=X",
    "EURCHF=X",
    "AUDJPY=X",
    "CADJPY=X",
    "CHFJPY=X",
]

DATA_SOURCE = "Yahoo Finance"
EXECUTION_ENABLED = False
TRADING_MODE = "ANALYSIS ONLY"

CACHE_SECONDS = 60
RATE_LIMIT_COOLDOWN = 180

LAGOS_TZ = ZoneInfo("Africa/Lagos")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("FOREX_AI_PRO_SCANNER")

_data_cache = {}
_cache_lock = threading.RLock()
_scan_lock = threading.Lock()
_rate_limit_until = 0
_last_scan = None


def utc_now():
    return datetime.now(timezone.utc)


def lagos_now():
    return datetime.now(LAGOS_TZ)


def iso_now():
    return utc_now().isoformat()


def market_timestamp():
    return lagos_now().isoformat()


def candle_timestamp(data):
    timestamp = pd.Timestamp(data.index[-1])

    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    else:
        timestamp = timestamp.tz_convert("UTC")

    return timestamp.isoformat()


def download_market_data(pair, interval=TIMEFRAME):
    global _rate_limit_until

    cache_key = (pair, interval)

    with _cache_lock:
        cached = _data_cache.get(cache_key)

        if cached and time.time() - cached["time"] < CACHE_SECONDS:
            return cached["data"].copy()

        if time.time() < _rate_limit_until:
            if cached:
                return cached["data"].copy()
            return None

    period = "5d" if interval == "5m" else "30d"

    try:
        data = yf.download(
            pair,
            period=period,
            interval=interval,
            progress=False,
            auto_adjust=False,
            threads=False,
            timeout=20
        )

        if data is None or data.empty:
            return None

        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)

        data = data.loc[:, ~data.columns.duplicated()]

        required = ["Open", "High", "Low", "Close"]

        if not all(column in data.columns for column in required):
            return None

        for column in required:
            data[column] = pd.to_numeric(
                data[column], errors="coerce"
            )

        data = data.dropna(subset=required)

        if len(data) < 50:
            return None

        with _cache_lock:
            _data_cache[cache_key] = {
                "time": time.time(),
                "data": data.copy()
            }
            _rate_limit_until = 0

        return data

    except Exception as error:
        error_text = str(error).lower()

        if any(term in error_text for term in (
            "rate limit", "too many requests", "429"
        )):
            with _cache_lock:
                _rate_limit_until = time.time() + RATE_LIMIT_COOLDOWN

            logger.warning("Yahoo Finance rate limit detected")
        else:
            logger.exception("Download failed for %s", pair)

        with _cache_lock:
            cached = _data_cache.get(cache_key)
            if cached:
                return cached["data"].copy()

        return None


def calculate_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1 / period, adjust=False
    ).mean()

    avg_loss = loss.ewm(
        alpha=1 / period, adjust=False
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)

    return (100 - 100 / (1 + rs)).fillna(50)


def calculate_atr(data, period=14):
    high = data["High"]
    low = data["Low"]
    close = data["Close"]

    previous_close = close.shift(1)

    ranges = pd.concat([
        high - low,
        (high - previous_close).abs(),
        (low - previous_close).abs()
    ], axis=1)

    return ranges.max(axis=1).ewm(
        alpha=1 / period, adjust=False
    ).mean()


def calculate_adx(data, period=14):
    high = data["High"]
    low = data["Low"]

    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (up_move > down_move) & (up_move > 0),
            up_move, 0
        ),
        index=data.index
    )

    minus_dm = pd.Series(
        np.where(
            (down_move > up_move) & (down_move > 0),
            down_move, 0
        ),
        index=data.index
    )

    atr = calculate_atr(data, period).replace(0, np.nan)

    plus_di = 100 * plus_dm.ewm(
        alpha=1 / period, adjust=False
    ).mean() / atr

    minus_di = 100 * minus_dm.ewm(
        alpha=1 / period, adjust=False
    ).mean() / atr

    denominator = (plus_di + minus_di).replace(0, np.nan)

    dx = 100 * (plus_di - minus_di).abs() / denominator

    return dx.ewm(
        alpha=1 / period, adjust=False
    ).mean().fillna(0)


def calculate_macd(series):
    ema12 = series.ewm(span=12, adjust=False).mean()
    ema26 = series.ewm(span=26, adjust=False).mean()

    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()

    return macd, signal, macd - signal


def analyze_indicators(data):
    close = data["Close"]

    ema9 = close.ewm(span=9, adjust=False).mean()
    ema21 = close.ewm(span=21, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()

    rsi = calculate_rsi(close)
    macd, macd_signal, histogram = calculate_macd(close)
    atr = calculate_atr(data)
    adx = calculate_adx(data)

    latest_close = float(close.iloc[-1])
    latest_atr = float(atr.iloc[-1])

    values = [
        latest_close,
        float(ema9.iloc[-1]),
        float(ema21.iloc[-1]),
        float(ema50.iloc[-1]),
        float(rsi.iloc[-1]),
        float(macd.iloc[-1]),
        float(macd_signal.iloc[-1]),
        float(histogram.iloc[-1]),
        latest_atr,
        float(adx.iloc[-1])
    ]

    if not all(np.isfinite(value) for value in values):
        raise ValueError("Invalid indicator values")

    latest_ema9 = values[1]
    latest_ema21 = values[2]
    latest_ema50 = values[3]
    latest_rsi = values[4]
    latest_macd = values[5]
    latest_macd_signal = values[6]
    latest_histogram = values[7]
    latest_adx = values[9]

    buy_score = 0
    sell_score = 0

    if latest_ema9 > latest_ema21:
        buy_score += 20
    elif latest_ema9 < latest_ema21:
        sell_score += 20

    if latest_close > latest_ema50:
        buy_score += 15
    elif latest_close < latest_ema50:
        sell_score += 15

    if 50 < latest_rsi < 70:
        buy_score += 15
    elif 30 < latest_rsi < 50:
        sell_score += 15

    if latest_macd > latest_macd_signal:
        buy_score += 20
    elif latest_macd < latest_macd_signal:
        sell_score += 20

    if latest_histogram > 0:
        buy_score += 10
    elif latest_histogram < 0:
        sell_score += 10

    if latest_adx >= 25:
        if buy_score > sell_score:
            buy_score += 20
        elif sell_score > buy_score:
            sell_score += 20

    buy_score = min(buy_score, 100)
    sell_score = min(sell_score, 100)

    if buy_score >= 65 and buy_score > sell_score:
        direction = "BUY"
    elif sell_score >= 65 and sell_score > buy_score:
        direction = "SELL"
    else:
        direction = "WAIT"

    entry = latest_close
    stop_loss = None
    take_profit = None

    if direction == "BUY":
        stop_loss = entry - latest_atr * 1.5
        take_profit = entry + latest_atr * 3
    elif direction == "SELL":
        stop_loss = entry + latest_atr * 1.5
        take_profit = entry - latest_atr * 3

    return {
        "direction": direction,
        "buy_score": round(buy_score, 2),
        "sell_score": round(sell_score, 2),
        "confidence": round(max(buy_score, sell_score), 2),
        "rsi": round(latest_rsi, 2),
        "ema9": round(latest_ema9, 6),
        "ema21": round(latest_ema21, 6),
        "ema50": round(latest_ema50, 6),
        "macd": round(latest_macd, 6),
        "macd_signal": round(latest_macd_signal, 6),
        "macd_histogram": round(latest_histogram, 6),
        "adx": round(latest_adx, 2),
        "atr": round(latest_atr, 6),
        "entry": round(entry, 6),
        "stop_loss": (
            round(stop_loss, 6) if stop_loss is not None else None
        ),
        "take_profit": (
            round(take_profit, 6) if take_profit is not None else None
        )
    }


def analyze_pair(pair):
    try:
        data = download_market_data(pair, TIMEFRAME)

        if data is None:
            return {
                "pair": pair,
                "direction": "WAIT",
                "signal": "WAIT",
                "timeframe": TIMEFRAME,
                "status": "DATA_UNAVAILABLE"
            }

        if len(data) > 2:
            data = data.iloc[:-1].copy()

        if len(data) < 50:
            raise ValueError("Insufficient completed candles")

        timestamp = candle_timestamp(data)
        indicators = analyze_indicators(data)

        return {
            "pair": pair,
            "symbol": pair,
            **indicators,
            "signal": indicators["direction"],
            "timeframe": TIMEFRAME,
            "signal_type": "CONFIRMED",
            "status": "OK",
            "market_price": round(float(data["Close"].iloc[-1]), 6),
            "candle_time_utc": timestamp,
            "entry_time_utc": timestamp,
            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),
            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "mode": TRADING_MODE
        }

    except Exception as error:
        logger.exception("Analysis failed for %s", pair)

        return {
            "pair": pair,
            "direction": "WAIT",
            "signal": "WAIT",
            "timeframe": TIMEFRAME,
            "status": "ERROR",
            "error": str(error),
            "timestamp": iso_now()
        }


def analyze_early_pair(pair):
    try:
        data = download_market_data(pair, EARLY_TIMEFRAME)

        if data is None:
            return {
                "pair": pair,
                "direction": "WAIT",
                "signal": "WAIT",
                "timeframe": EARLY_TIMEFRAME,
                "signal_type": "EARLY_ENTRY",
                "status": "DATA_UNAVAILABLE"
            }

        if len(data) > 2:
            data = data.iloc[:-1].copy()

        if len(data) < 50:
            raise ValueError("Insufficient completed candles")

        timestamp = candle_timestamp(data)
        indicators = analyze_indicators(data)
        direction = indicators["direction"]

        return {
            "pair": pair,
            **indicators,
            "signal": direction,
            "timeframe": EARLY_TIMEFRAME,
            "signal_type": "EARLY_ENTRY",
            "status": "OK",
            "market_price": round(float(data["Close"].iloc[-1]), 6),
            "candle_time_utc": timestamp,
            "entry_time_utc": timestamp,
            "expected_entry_time_utc": timestamp,
            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),
            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "mode": TRADING_MODE
        }

    except Exception as error:
        logger.exception("Early analysis failed for %s", pair)

        return {
            "pair": pair,
            "direction": "WAIT",
            "signal": "WAIT",
            "timeframe": EARLY_TIMEFRAME,
            "signal_type": "EARLY_ENTRY",
            "status": "ERROR",
            "error": str(error),
            "timestamp": iso_now()
        }


def scan_all(force=False):
    global _last_scan

    if not _scan_lock.acquire(blocking=False):
        return {
            "status": "busy",
            "error": "A scan is already running",
            "signals": [],
            "confirmed_signals": [],
            "early_signals": [],
            "results": []
        }

    try:
        logger.info("Starting FOREX AI PRO scan")

        confirmed_signals = []
        early_signals = []
        results = []

        successful_scans = 0
        failed_scans = 0

        for pair in PAIRS:
            main = analyze_pair(pair)
            early = analyze_early_pair(pair)

            results.append({
                "pair": pair,
                "main": main,
                "early": early
            })

            if main.get("status") == "OK":
                successful_scans += 1

                if main["direction"] in ("BUY", "SELL"):
                    confirmed_signals.append(main)
            else:
                failed_scans += 1

            if (
                early.get("status") == "OK"
                and early["direction"] in ("BUY", "SELL")
            ):
                early_signals.append(early)

        response = {
            "status": "online",
            "name": "FOREX AI PRO",
            "version": APP_VERSION,
            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),
            "timeframe": TIMEFRAME,
            "early_timeframe": EARLY_TIMEFRAME,
            "pairs_monitored": len(PAIRS),
            "successful_scans": successful_scans,
            "failed_scans": failed_scans,
            "confirmed_signal_count": len(confirmed_signals),
            "early_signal_count": len(early_signals),
            "signals": confirmed_signals,
            "confirmed_signals": confirmed_signals,
            "early_signals": early_signals,
            "results": results,
            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "trading_execution": "DISABLED",
            "mode": TRADING_MODE
        }

        _last_scan = {
            "time": time.time(),
            "data": copy.deepcopy(response)
        }

        logger.info(
            "Scan completed: %s successful, %s failed",
            successful_scans,
            failed_scans
        )

        return response

    except Exception as error:
        logger.exception("Full scan failed")

        return {
            "status": "error",
            "name": "FOREX AI PRO",
            "version": APP_VERSION,
            "error": str(error),
            "timestamp": iso_now(),
            "timeframe": TIMEFRAME,
            "early_timeframe": EARLY_TIMEFRAME,
            "pairs_monitored": len(PAIRS),
            "signals": [],
            "confirmed_signals": [],
            "early_signals": [],
            "results": [],
            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "mode": TRADING_MODE
        }

    finally:
        _scan_lock.release()


def scanner_info():
    return {
        "name": "FOREX AI PRO",
        "version": APP_VERSION,
        "pairs": list(PAIRS),
        "pairs_monitored": len(PAIRS),
        "timeframe": TIMEFRAME,
        "early_timeframe": EARLY_TIMEFRAME,
        "data_source": DATA_SOURCE,
        "execution_enabled": False,
        "trading_execution": "DISABLED",
        "mode": TRADING_MODE,
        "cache_seconds": CACHE_SECONDS,
        "rate_limit_cooldown": RATE_LIMIT_COOLDOWN,
        "timezone": "Africa/Lagos",
        "status": "online"
    }


def get_last_scan():
    if _last_scan is None:
        return None

    return copy.deepcopy(_last_scan["data"])


def clear_cache():
    with _cache_lock:
        _data_cache.clear()

    logger.info("Scanner cache cleared")
