
import copy
import logging
import threading
import time

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf


# ==========================================
# FOREX AI PRO V4.2
# COMPLETE SCANNER ENGINE
# ==========================================

APP_VERSION = "4.2.0"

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

# ==========================================
# CACHE AND THREAD CONTROL
# ==========================================

_data_cache = {}
_cache_lock = threading.RLock()

_scan_lock = threading.RLock()

_rate_limit_until = 0

_last_scan = None


# ==========================================
# TIME FUNCTIONS
# ==========================================

def utc_now():
    return datetime.now(timezone.utc)


def lagos_now():
    return datetime.now(LAGOS_TZ)


def iso_now():
    return utc_now().isoformat()


def market_timestamp():
    return lagos_now().isoformat()


# ==========================================
# DATA DOWNLOAD ENGINE
# ==========================================

def download_market_data(pair, interval=TIMEFRAME):

    global _rate_limit_until

    cache_key = (pair, interval)

    with _cache_lock:

        cached = _data_cache.get(cache_key)

        if cached:

            age = time.time() - cached["time"]

            if age < CACHE_SECONDS:
                return cached["data"].copy()

        if time.time() < _rate_limit_until:

            if cached:
                return cached["data"].copy()

            logger.warning(
                "Yahoo Finance cooldown active for %s",
                pair
            )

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
            logger.warning("No market data for %s", pair)
            return None

        if isinstance(data.columns, pd.MultiIndex):

            data.columns = data.columns.get_level_values(0)

        data = data.loc[:, ~data.columns.duplicated()]

        required = [
            "Open",
            "High",
            "Low",
            "Close",
        ]

        if not all(col in data.columns for col in required):
            logger.warning("Invalid OHLC data for %s", pair)
            return None

        data = data.dropna(subset=required)

        if len(data) < 50:
            logger.warning("Insufficient candles for %s", pair)
            return None

        for column in required:
            data[column] = pd.to_numeric(
                data[column],
                errors="coerce"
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

        if any(term in error_text for term in [
            "rate limit",
            "too many requests",
            "429",
        ]):

            with _cache_lock:
                _rate_limit_until = (
                    time.time() + RATE_LIMIT_COOLDOWN
                )

            logger.warning(
                "Yahoo Finance rate limit detected."
            )

        else:

            logger.exception(
                "Download failed for %s: %s",
                pair,
                error
            )

        with _cache_lock:

            cached = _data_cache.get(cache_key)

            if cached:
                return cached["data"].copy()

        return None


# ==========================================
# TECHNICAL INDICATORS
# ==========================================

def calculate_rsi(series, period=14):

    delta = series.diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()

    avg_loss = loss.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)

    rsi = 100 - (100 / (1 + rs))

    return rsi.fillna(50)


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

    true_range = ranges.max(axis=1)

    return true_range.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()


def calculate_adx(data, period=14):

    high = data["High"]
    low = data["Low"]

    up_move = high.diff()

    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (up_move > down_move) & (up_move > 0),
            up_move,
            0
        ),
        index=data.index
    )

    minus_dm = pd.Series(
        np.where(
            (down_move > up_move) & (down_move > 0),
            down_move,
            0
        ),
        index=data.index
    )

    atr = calculate_atr(data, period)

    plus_di = (
        100 * plus_dm.ewm(
            alpha=1 / period,
            adjust=False
        ).mean() / atr.replace(0, np.nan)
    )

    minus_di = (
        100 * minus_dm.ewm(
            alpha=1 / period,
            adjust=False
        ).mean() / atr.replace(0, np.nan)
    )

    denominator = (
        plus_di + minus_di
    ).replace(0, np.nan)

    dx = (
        100 * (plus_di - minus_di).abs()
        / denominator
    )

    return dx.ewm(
        alpha=1 / period,
        adjust=False
    ).mean().fillna(0)


def calculate_macd(series):

    ema12 = series.ewm(
        span=12,
        adjust=False
    ).mean()

    ema26 = series.ewm(
        span=26,
        adjust=False
    ).mean()

    macd = ema12 - ema26

    signal = macd.ewm(
        span=9,
        adjust=False
    ).mean()

    histogram = macd - signal

    return macd, signal, histogram


# ==========================================
# INDICATOR ANALYSIS
# ==========================================

def analyze_indicators(data):

    close = data["Close"]

    ema9 = close.ewm(
        span=9,
        adjust=False
    ).mean()

    ema21 = close.ewm(
        span=21,
        adjust=False
    ).mean()

    ema50 = close.ewm(
        span=50,
        adjust=False
    ).mean()

    rsi = calculate_rsi(close)

    macd, macd_signal, histogram = (
        calculate_macd(close)
    )

    atr = calculate_atr(data)

    adx = calculate_adx(data)

    latest_close = float(close.iloc[-1])

    latest_rsi = float(rsi.iloc[-1])

    latest_ema9 = float(ema9.iloc[-1])

    latest_ema21 = float(ema21.iloc[-1])

    latest_ema50 = float(ema50.iloc[-1])

    latest_macd = float(macd.iloc[-1])

    latest_macd_signal = float(
        macd_signal.iloc[-1]
    )

    latest_histogram = float(
        histogram.iloc[-1]
    )

    latest_atr = float(atr.iloc[-1])

    latest_adx = float(adx.iloc[-1])

    buy_score = 0
    sell_score = 0

    # EMA TREND

    if latest_ema9 > latest_ema21:
        buy_score += 20

    elif latest_ema9 < latest_ema21:
        sell_score += 20

    if latest_close > latest_ema50:
        buy_score += 15

    elif latest_close < latest_ema50:
        sell_score += 15

    # RSI

    if 50 < latest_rsi < 70:
        buy_score += 15

    elif 30 < latest_rsi < 50:
        sell_score += 15

    # MACD

    if latest_macd > latest_macd_signal:
        buy_score += 20

    elif latest_macd < latest_macd_signal:
        sell_score += 20

    # MOMENTUM

    if latest_histogram > 0:
        buy_score += 10

    elif latest_histogram < 0:
        sell_score += 10

    # TREND STRENGTH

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

    if direction == "BUY":

        entry = latest_close

        stop_loss = entry - (latest_atr * 1.5)

        take_profit = entry + (latest_atr * 3)

    elif direction == "SELL":

        entry = latest_close

        stop_loss = entry + (latest_atr * 1.5)

        take_profit = entry - (latest_atr * 3)

    else:

        entry = latest_close
        stop_loss = None
        take_profit = None

    return {
        "direction": direction,
        "buy_score": round(buy_score, 2),
        "sell_score": round(sell_score, 2),
        "confidence": round(
            max(buy_score, sell_score), 2
        ),
        "rsi": round(latest_rsi, 2),
        "ema9": round(latest_ema9, 6),
        "ema21": round(latest_ema21, 6),
        "ema50": round(latest_ema50, 6),
        "macd": round(latest_macd, 6),
        "macd_signal": round(
            latest_macd_signal, 6
        ),
        "macd_histogram": round(
            latest_histogram, 6
        ),
        "adx": round(latest_adx, 2),
        "atr": round(latest_atr, 6),
        "entry": round(entry, 6),
        "stop_loss": (
            round(stop_loss, 6)
            if stop_loss is not None else None
        ),
        "take_profit": (
            round(take_profit, 6)
            if take_profit is not None else None
        ),
    }


# ==========================================
# MAIN 15-MINUTE ANALYSIS
# ==========================================

def analyze_pair(pair):

    try:

        data = download_market_data(
            pair,
            TIMEFRAME
        )

        if data is None:

            return {
                "pair": pair,
                "direction": "WAIT",
                "signal": "WAIT",
                "timeframe": TIMEFRAME,
                "status": "DATA_UNAVAILABLE",
                "data_source": DATA_SOURCE,
                "timestamp": iso_now(),
                "execution_enabled": False,
                "mode": TRADING_MODE
            }

        # Ignore the still-forming candle.

        if len(data) > 2:
            data = data.iloc[:-1].copy()

        if len(data) < 50:
            raise ValueError("Insufficient completed candles")

        indicators = analyze_indicators(data)

        return {
            "pair": pair,
            "symbol": pair,
            **indicators,
            "signal": indicators["direction"],
            "timeframe": TIMEFRAME,
            "signal_type": "CONFIRMED",
            "status": "OK",
            "market_price": round(
                float(data["Close"].iloc[-1]), 6
            ),
            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),
            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "mode": TRADING_MODE
        }

    except Exception as error:

        logger.exception(
            "Analysis failed for %s",
            pair
        )

        return {
            "pair": pair,
            "direction": "WAIT",
            "signal": "WAIT",
            "timeframe": TIMEFRAME,
            "status": "ERROR",
            "error": str(error),
            "timestamp": iso_now(),
            "execution_enabled": False,
            "mode": TRADING_MODE
        }


# ==========================================
# 5-MINUTE EARLY-ENTRY MONITOR
# ==========================================

def analyze_early_pair(pair):

    try:

        data = download_market_data(
            pair,
            EARLY_TIMEFRAME
        )

        if data is None:

            return {
                "pair": pair,
                "direction": "WAIT",
                "signal": "WAIT",
                "timeframe": EARLY_TIMEFRAME,
                "signal_type": "EARLY_ENTRY",
                "status": "DATA_UNAVAILABLE",
                "timestamp": iso_now()
            }

        # Use completed candles only.

        if len(data) > 2:
            data = data.iloc[:-1].copy()

        if len(data) < 50:
            raise ValueError("Insufficient completed candles")

        indicators = analyze_indicators(data)

        direction = indicators["direction"]

        if direction == "WAIT":
            early_direction = "WAIT"
        else:
            early_direction = direction

        return {
            "pair": pair,
            "direction": early_direction,
            "signal": early_direction,
            "timeframe": EARLY_TIMEFRAME,
            "signal_type": "EARLY_ENTRY",
            "buy_score": indicators["buy_score"],
            "sell_score": indicators["sell_score"],
            "confidence": indicators["confidence"],
            "rsi": indicators["rsi"],
            "entry": indicators["entry"],
            "stop_loss": indicators["stop_loss"],
            "take_profit": indicators["take_profit"],
            "market_price": round(
                float(data["Close"].iloc[-1]), 6
            ),
            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),
            "data_source": DATA_SOURCE,
            "status": "OK",
            "execution_enabled": False,
            "mode": TRADING_MODE
        }

    except Exception as error:

        logger.exception(
            "Early analysis failed for %s",
            pair
        )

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


# ==========================================
# COMPLETE MARKET SCAN
# ==========================================

def scan_all(force=False):

    global _last_scan

    with _scan_lock:

        try:

            logger.info(
                "Starting FOREX AI PRO V4.2 scan"
            )

            confirmed_signals = []
            early_signals = []
            results = []

            successful_scans = 0
            failed_scans = 0

            for pair in PAIRS:

                # Main 15-minute analysis

                main = analyze_pair(pair)

                # Early 5-minute monitoring

                early = analyze_early_pair(pair)

                results.append({
                    "pair": pair,
                    "main": main,
                    "early": early
                })

                if main.get("status") == "OK":

                    successful_scans += 1

                    if main["direction"] in [
                        "BUY",
                        "SELL"
                    ]:
                        confirmed_signals.append(main)

                else:
                    failed_scans += 1

                if (
                    early.get("status") == "OK"
                    and early["direction"] in [
                        "BUY",
                        "SELL"
                    ]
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
                "confirmed_signal_count": len(
                    confirmed_signals
                ),
                "early_signal_count": len(
                    early_signals
                ),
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


# ==========================================
# SCANNER INFORMATION
# ==========================================

def scanner_info():

    return {
        "name": "FOREX AI PRO",
        "version": APP_VERSION,
        "pairs": PAIRS,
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
