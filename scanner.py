
import copy
import logging
import threading
import time

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf


# =====================================================
# FOREX AI PRO V5.0.0
# =====================================================

APP_VERSION = "5.0.0"

TIMEFRAME = "15m"
EARLY_TIMEFRAME = "5m"

PAIRS = [
    # Original 14 pairs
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

    # 16 additional pairs
    "EURAUD=X",
    "EURNZD=X",
    "EURCAD=X",
    "GBPAUD=X",
    "GBPCAD=X",
    "GBPNZD=X",
    "GBPCHF=X",
    "AUDCAD=X",
    "AUDCHF=X",
    "AUDNZD=X",
    "NZDCAD=X",
    "NZDJPY=X",
    "NZDCHF=X",
    "CADCHF=X",
    "USDSEK=X",
    "USDNOK=X",
]

DATA_SOURCE = "Yahoo Finance"
EXECUTION_ENABLED = False
TRADING_MODE = "ANALYSIS ONLY"

CACHE_SECONDS = 60
RATE_LIMIT_COOLDOWN = 180
MINIMUM_CANDLES = 60
SIGNAL_THRESHOLD = 70

# Space requests to reduce provider rate-limit risk.
REQUEST_INTERVAL_SECONDS = 1.0

LAGOS_TZ = ZoneInfo("Africa/Lagos")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("FOREX_AI_PRO_V5")

_data_cache = {}
_cache_lock = threading.RLock()
_request_lock = threading.Lock()
_scan_lock = threading.Lock()

_rate_limit_until = 0
_last_request_time = 0
_last_scan = None


# =====================================================
# TIME HELPERS
# =====================================================

def utc_now():
    return datetime.now(timezone.utc)


def lagos_now():
    return datetime.now(LAGOS_TZ)


def iso_now():
    return utc_now().isoformat()


def market_timestamp():
    return lagos_now().isoformat()


def to_lagos_time(timestamp):
    if not timestamp:
        return None

    try:
        value = pd.Timestamp(timestamp)

        if value.tzinfo is None:
            value = value.tz_localize("UTC")

        return value.tz_convert(LAGOS_TZ).isoformat()

    except Exception:
        return None


def candle_timestamp(data):
    timestamp = pd.Timestamp(data.index[-1])

    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    else:
        timestamp = timestamp.tz_convert("UTC")

    return timestamp.isoformat()


# =====================================================
# CACHE
# =====================================================

def clear_cache():
    global _rate_limit_until

    with _cache_lock:
        _data_cache.clear()
        _rate_limit_until = 0

    logger.info("V5.0 cache cleared")


def cache_info():
    with _cache_lock:
        return {
            "cached_items": len(_data_cache),
            "rate_limited": time.time() < _rate_limit_until
        }


# =====================================================
# MARKET DATA
# =====================================================

def _wait_for_request_slot():
    global _last_request_time

    with _request_lock:
        elapsed = time.monotonic() - _last_request_time

        if elapsed < REQUEST_INTERVAL_SECONDS:
            time.sleep(REQUEST_INTERVAL_SECONDS - elapsed)

        _last_request_time = time.monotonic()


def _normalise_market_data(data, pair):
    if data is None or data.empty:
        return None

    if isinstance(data.columns, pd.MultiIndex):
        required = {"Open", "High", "Low", "Close"}
        selected = False

        for level in range(data.columns.nlevels):
            values = set(data.columns.get_level_values(level))

            if required.issubset(values):
                data.columns = data.columns.get_level_values(level)
                selected = True
                break

        if not selected:
            logger.warning("Could not normalise columns for %s", pair)
            return None

    data = data.loc[:, ~data.columns.duplicated()].copy()

    required = ["Open", "High", "Low", "Close"]

    if not all(column in data.columns for column in required):
        logger.warning("OHLC columns missing for %s", pair)
        return None

    for column in required:
        data[column] = pd.to_numeric(
            data[column],
            errors="coerce"
        )

    data = data.dropna(subset=required)
    data = data[~data.index.duplicated(keep="last")]
    data = data.sort_index()

    if len(data) < MINIMUM_CANDLES:
        logger.warning(
            "Insufficient candles for %s: %s",
            pair,
            len(data)
        )
        return None

    return data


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
        _wait_for_request_slot()

        data = yf.download(
            pair,
            period=period,
            interval=interval,
            progress=False,
            auto_adjust=False,
            threads=False,
            timeout=20
        )

        data = _normalise_market_data(data, pair)

        if data is None:
            return None

        with _cache_lock:
            _data_cache[cache_key] = {
                "time": time.time(),
                "data": data.copy()
            }

            _rate_limit_until = 0

        return data.copy()

    except Exception as error:
        error_text = str(error).lower()

        if any(term in error_text for term in (
            "rate limit",
            "too many requests",
            "429"
        )):
            with _cache_lock:
                _rate_limit_until = (
                    time.time() + RATE_LIMIT_COOLDOWN
                )

            logger.warning("Yahoo Finance rate limit detected")

        else:
            logger.exception(
                "Download failed for %s (%s)",
                pair,
                interval
            )

        with _cache_lock:
            cached = _data_cache.get(cache_key)

            if cached:
                return cached["data"].copy()

        return None


# =====================================================
# TECHNICAL INDICATORS
# =====================================================

def calculate_rsi(series, period=14):
    delta = series.diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    average_gain = gain.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()

    average_loss = loss.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()

    rs = average_gain / average_loss.replace(0, np.nan)

    result = 100 - (100 / (1 + rs))

    result = result.mask(
        (average_loss == 0) & (average_gain > 0),
        100
    )

    result = result.mask(
        (average_loss == 0) & (average_gain == 0),
        50
    )

    return result.fillna(50)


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
        alpha=1 / period,
        adjust=False
    ).mean()


def calculate_adx(data, period=14):
    high = data["High"]
    low = data["Low"]

    upward_move = high.diff()
    downward_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (upward_move > downward_move) & (upward_move > 0),
            upward_move,
            0
        ),
        index=data.index
    )

    minus_dm = pd.Series(
        np.where(
            (downward_move > upward_move) & (downward_move > 0),
            downward_move,
            0
        ),
        index=data.index
    )

    atr = calculate_atr(data, period).replace(0, np.nan)

    plus_di = (
        100 * plus_dm.ewm(
            alpha=1 / period,
            adjust=False
        ).mean() / atr
    )

    minus_di = (
        100 * minus_dm.ewm(
            alpha=1 / period,
            adjust=False
        ).mean() / atr
    )

    denominator = (plus_di + minus_di).replace(0, np.nan)

    dx = (
        100 * (plus_di - minus_di).abs()
        / denominator
    )

    return dx.ewm(
        alpha=1 / period,
        adjust=False
    ).mean().fillna(0)


def calculate_macd(series):
    ema12 = series.ewm(span=12, adjust=False).mean()
    ema26 = series.ewm(span=26, adjust=False).mean()

    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()

    return macd, signal, macd - signal


def calculate_bollinger(series, period=20):
    middle = series.rolling(period).mean()
    deviation = series.rolling(period).std()

    upper = middle + (2 * deviation)
    lower = middle - (2 * deviation)

    return upper, middle, lower


# =====================================================
# V5.0 INDICATOR ANALYSIS
# =====================================================

def analyze_indicators(data):
    if data is None or len(data) < MINIMUM_CANDLES:
        raise ValueError("Insufficient market candles")

    close = data["Close"]

    ema9 = close.ewm(span=9, adjust=False).mean()
    ema21 = close.ewm(span=21, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()

    rsi = calculate_rsi(close)
    macd, macd_signal, histogram = calculate_macd(close)

    atr = calculate_atr(data)
    adx = calculate_adx(data)

    bb_upper, bb_middle, bb_lower = calculate_bollinger(close)

    values = {
        "close": float(close.iloc[-1]),
        "previous_close": float(close.iloc[-2]),
        "ema9": float(ema9.iloc[-1]),
        "ema21": float(ema21.iloc[-1]),
        "ema50": float(ema50.iloc[-1]),
        "rsi": float(rsi.iloc[-1]),
        "macd": float(macd.iloc[-1]),
        "macd_signal": float(macd_signal.iloc[-1]),
        "histogram": float(histogram.iloc[-1]),
        "atr": float(atr.iloc[-1]),
        "adx": float(adx.iloc[-1]),
        "bb_upper": float(bb_upper.iloc[-1]),
        "bb_middle": float(bb_middle.iloc[-1]),
        "bb_lower": float(bb_lower.iloc[-1])
    }

    if not all(np.isfinite(value) for value in values.values()):
        raise ValueError("Invalid indicator values")

    buy_score = 0
    sell_score = 0

    # EMA direction
    if values["ema9"] > values["ema21"]:
        buy_score += 25
    elif values["ema9"] < values["ema21"]:
        sell_score += 25

    # EMA50 trend
    if values["close"] > values["ema50"]:
        buy_score += 15
    elif values["close"] < values["ema50"]:
        sell_score += 15

    # RSI momentum
    if 52 <= values["rsi"] <= 70:
        buy_score += 15
    elif 30 <= values["rsi"] <= 48:
        sell_score += 15

    # MACD direction
    if values["macd"] > values["macd_signal"]:
        buy_score += 15
    elif values["macd"] < values["macd_signal"]:
        sell_score += 15

    # MACD histogram
    if values["histogram"] > 0:
        buy_score += 10
    elif values["histogram"] < 0:
        sell_score += 10

    # Trend strength
    if values["adx"] >= 25:
        if buy_score > sell_score:
            buy_score += 10
        elif sell_score > buy_score:
            sell_score += 10

    # Bollinger confirmation
    if values["close"] > values["bb_middle"]:
        buy_score += 5
    elif values["close"] < values["bb_middle"]:
        sell_score += 5

    # Candle momentum
    if values["close"] > values["previous_close"]:
        buy_score += 5
    elif values["close"] < values["previous_close"]:
        sell_score += 5

    buy_score = min(buy_score, 100)
    sell_score = min(sell_score, 100)

    if values["atr"] <= 0:
        direction = "WAIT"
    elif buy_score >= SIGNAL_THRESHOLD and buy_score > sell_score:
        direction = "BUY"
    elif sell_score >= SIGNAL_THRESHOLD and sell_score > buy_score:
        direction = "SELL"
    else:
        direction = "WAIT"

    entry = values["close"]
    stop_loss = None
    take_profit = None

    if direction == "BUY":
        stop_loss = entry - values["atr"] * 1.5
        take_profit = entry + values["atr"] * 3

    elif direction == "SELL":
        stop_loss = entry + values["atr"] * 1.5
        take_profit = entry - values["atr"] * 3

    if values["adx"] >= 25:
        trend_strength = "STRONG"
    elif values["adx"] >= 20:
        trend_strength = "MODERATE"
    else:
        trend_strength = "WEAK"

    confidence = max(buy_score, sell_score)

    return {
        "direction": direction,
        "buy_score": round(buy_score, 2),
        "sell_score": round(sell_score, 2),
        "confidence": round(confidence, 2),
        "confluence": round(confidence, 2),

        "signal_quality": (
            "QUALIFIED"
            if direction in ("BUY", "SELL")
            else "NO CONFIRMED SETUP"
        ),

        "trend_strength": trend_strength,

        "rsi": round(values["rsi"], 2),

        "ema9": round(values["ema9"], 6),
        "ema21": round(values["ema21"], 6),
        "ema50": round(values["ema50"], 6),

        "macd": round(values["macd"], 6),
        "macd_signal": round(values["macd_signal"], 6),
        "macd_histogram": round(values["histogram"], 6),

        "adx": round(values["adx"], 2),
        "atr": round(values["atr"], 6),

        "bollinger_upper": round(values["bb_upper"], 6),
        "bollinger_middle": round(values["bb_middle"], 6),
        "bollinger_lower": round(values["bb_lower"], 6),

        "entry": round(entry, 6),

        "stop_loss": (
            round(stop_loss, 6)
            if stop_loss is not None else None
        ),

        "take_profit": (
            round(take_profit, 6)
            if take_profit is not None else None
        )
    }


# =====================================================
# COMPLETED CANDLE FILTER
# =====================================================

def get_completed_candles(data):
    if data is None or len(data) <= MINIMUM_CANDLES:
        return None

    completed = data.iloc[:-1].copy()

    if len(completed) < MINIMUM_CANDLES:
        return None

    return completed


# =====================================================
# MAIN 15-MINUTE ANALYSIS
# =====================================================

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

        data = get_completed_candles(data)

        if data is None:
            raise ValueError("Insufficient completed candles")

        timestamp = candle_timestamp(data)
        local_timestamp = to_lagos_time(timestamp)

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
                float(data["Close"].iloc[-1]),
                6
            ),

            "candle_time_utc": timestamp,
            "entry_time_utc": timestamp,
            "entry_time_local": local_timestamp,

            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),

            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "mode": TRADING_MODE
        }

    except Exception as error:
        logger.exception("Main analysis failed for %s", pair)

        return {
            "pair": pair,
            "direction": "WAIT",
            "signal": "WAIT",
            "timeframe": TIMEFRAME,
            "status": "ERROR",
            "error": str(error),
            "timestamp": iso_now()
        }


# =====================================================
# EARLY 5-MINUTE ANALYSIS
# =====================================================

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

        data = get_completed_candles(data)

        if data is None:
            raise ValueError("Insufficient completed candles")

        timestamp = candle_timestamp(data)
        local_timestamp = to_lagos_time(timestamp)

        indicators = analyze_indicators(data)
        direction = indicators["direction"]

        return {
            "pair": pair,

            **indicators,

            "signal": direction,
            "timeframe": EARLY_TIMEFRAME,
            "signal_type": "EARLY_ENTRY",
            "status": "OK",

            "market_price": round(
                float(data["Close"].iloc[-1]),
                6
            ),

            "candle_time_utc": timestamp,
            "entry_time_utc": timestamp,
            "expected_entry_time_utc": timestamp,

            "expected_entry_time_local": local_timestamp,
            "entry_time_local": local_timestamp,

            "timestamp": iso_now(),
            "local_timestamp": market_timestamp(),

            "warning": (
                "Early warning only. "
                "Wait for confirmed analysis before trading."
            ),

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


# =====================================================
# BEST OPPORTUNITY
# =====================================================

def find_best_opportunity(signals):
    qualified = [
        signal for signal in signals
        if signal.get("direction") in ("BUY", "SELL")
        and signal.get("status") == "OK"
    ]

    if not qualified:
        return None

    return max(
        qualified,
        key=lambda item: (
            item.get("confluence", 0),
            item.get("adx", 0)
        )
    )


# =====================================================
# COMPLETE MARKET SCAN
# =====================================================

def scan_all(force=False):
    global _last_scan

    if not _scan_lock.acquire(blocking=False):
        return {
            "status": "busy",
            "error": "A scan is already running",
            "signals": [],
            "confirmed_signals": [],
            "early_signals": [],
            "results": [],
            "pair_results": [],
            "execution_enabled": False
        }

    try:
        logger.info("Starting FOREX AI PRO V%s scan", APP_VERSION)

        if force:
            clear_cache()

        confirmed_signals = []
        early_signals = []
        results = []
        pair_results = []
        errors = []

        successful_scans = 0
        failed_scans = 0
        early_successful_scans = 0

        for pair in PAIRS:
            main = analyze_pair(pair)
            early = analyze_early_pair(pair)

            pair_results.append({
                "pair": pair,
                "main": main,
                "early": early
            })

            results.append(main)

            if main.get("status") == "OK":
                successful_scans += 1

                if main.get("direction") in ("BUY", "SELL"):
                    confirmed_signals.append(main)

            else:
                failed_scans += 1

                errors.append({
                    "pair": pair,
                    "error": main.get(
                        "error",
                        main.get("status", "Unknown error")
                    )
                })

            if early.get("status") == "OK":
                early_successful_scans += 1

                if early.get("direction") in ("BUY", "SELL"):
                    early_signals.append(early)

        best_opportunity = find_best_opportunity(
            confirmed_signals
        )

        now = iso_now()

        if successful_scans == len(PAIRS):
            data_status = "ALL PAIRS AVAILABLE"
        elif successful_scans > 0:
            data_status = (
                f"PARTIAL DATA: "
                f"{successful_scans}/{len(PAIRS)} PAIRS"
            )
        else:
            data_status = "MARKET DATA UNAVAILABLE"

        market_status = (
            "MARKET DATA AVAILABLE"
            if successful_scans > 0
            else "MARKET DATA UNAVAILABLE"
        )

        early_monitor_status = (
            f"{early_successful_scans}/{len(PAIRS)} PAIRS ANALYZED"
        )

        if not confirmed_signals:
            message = "No setup passed V5.0 confirmation rules."
        else:
            message = (
                f"{len(confirmed_signals)} qualified "
                "confirmed signal(s) detected."
            )

        response = {
            "status": (
                "online"
                if successful_scans > 0
                else "degraded"
            ),

            "name": "FOREX AI PRO",
            "version": APP_VERSION,

            "timestamp": now,
            "local_timestamp": market_timestamp(),

            "timeframe": TIMEFRAME,
            "early_timeframe": EARLY_TIMEFRAME,

            "pairs_requested": len(PAIRS),
            "pairs_monitored": len(PAIRS),

            "successful_scans": successful_scans,
            "failed_scans": failed_scans,

            "confirmed_signal_count": len(confirmed_signals),
            "early_signal_count": len(early_signals),

            "buy_count": sum(
                1 for item in confirmed_signals
                if item["direction"] == "BUY"
            ),

            "sell_count": sum(
                1 for item in confirmed_signals
                if item["direction"] == "SELL"
            ),

            "results": results,

            "signals": confirmed_signals,
            "confirmed_signals": confirmed_signals,
            "early_signals": early_signals,

            "pair_results": pair_results,
            "best_opportunity": best_opportunity,

            "market_status": market_status,
            "data_status": data_status,
            "early_monitor_status": early_monitor_status,

            "message": message,
            "errors": errors,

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
            "Scan complete: %s successful, %s failed, "
            "%s confirmed, %s early",
            successful_scans,
            failed_scans,
            len(confirmed_signals),
            len(early_signals)
        )

        return response

    except Exception as error:
        logger.exception("Full V5.0 scan failed")

        return {
            "status": "error",
            "name": "FOREX AI PRO",
            "version": APP_VERSION,

            "error": str(error),
            "timestamp": iso_now(),

            "timeframe": TIMEFRAME,
            "early_timeframe": EARLY_TIMEFRAME,

            "pairs_requested": len(PAIRS),
            "pairs_monitored": len(PAIRS),

            "successful_scans": 0,
            "failed_scans": len(PAIRS),

            "signals": [],
            "confirmed_signals": [],
            "early_signals": [],
            "results": [],
            "pair_results": [],

            "best_opportunity": None,

            "market_status": "ERROR",
            "data_status": "MARKET DATA UNAVAILABLE",
            "early_monitor_status": "ERROR",

            "message": "V5.0 scanner failed.",
            "errors": [],

            "data_source": DATA_SOURCE,
            "execution_enabled": False,
            "trading_execution": "DISABLED",
            "mode": TRADING_MODE
        }

    finally:
        _scan_lock.release()


# =====================================================
# SCANNER INFORMATION
# =====================================================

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
        "request_interval_seconds": REQUEST_INTERVAL_SECONDS,

        "minimum_candles": MINIMUM_CANDLES,
        "signal_threshold": SIGNAL_THRESHOLD,

        "timezone": "Africa/Lagos",
        "status": "online"
    }


# =====================================================
# LAST SCAN
# =====================================================

def get_last_scan():
    if _last_scan is None:
        return None

    return copy.deepcopy(_last_scan["data"])


# =====================================================
# END OF FOREX AI PRO V5.0.0
# =====================================================
