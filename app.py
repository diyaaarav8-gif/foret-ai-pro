import os
from pathlib import Path
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from scanner import scan_all, PAIRS, TIMEFRAME

# ==========================================
# FOREX AI PRO V4.1
# ==========================================

APP_VERSION = "4.1.0"
BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="FOREX AI PRO V4.1",
    description="Multi-Pair Intelligent Forex Market Scanner",
    version=APP_VERSION
)

# ==========================================
# DASHBOARD
# ==========================================

@app.get("/", response_class=HTMLResponse)
def home():

    html_file = BASE_DIR / "index.html"

    if not html_file.exists():
        raise HTTPException(
            status_code=404,
            detail="Dashboard file not found"
        )

    return html_file.read_text(encoding="utf-8")


# ==========================================
# SYSTEM HEALTH
# ==========================================

@app.get("/api/health")
def health():

    now = datetime.now(timezone.utc)

    return {
        "status": "online",
        "name": "FOREX AI PRO V4.1",
        "version": APP_VERSION,
        "utc": now.isoformat(),
        "timeframe": TIMEFRAME,
        "pairs_monitored": len(PAIRS),
        "execution_enabled": False,
        "trading_execution": "DISABLED",
        "mode": "ANALYSIS ONLY",
        "data_source": "Yahoo Finance"
    }


# ==========================================
# FOREX MARKET SCANNER
# ==========================================

@app.get("/api/scan")
def scan(force: bool = False):

    try:

        result = scan_all(force=force)

        return result

    except Exception as error:

        raise HTTPException(
            status_code=500,
            detail=f"Scanner error: {str(error)}"
        )


# ==========================================
# SYSTEM INFORMATION
# ==========================================

@app.get("/api/info")
def system_info():

    return {
        "product": "FOREX AI PRO V4.1",
        "version": APP_VERSION,
        "pairs": list(PAIRS.keys()),
        "total_pairs": len(PAIRS),
        "timeframe": TIMEFRAME,
        "scanner": "ACTIVE",
        "execution": "DISABLED",
        "mode": "INDEPENDENT SIGNAL GENERATION",
        "market_data": "Yahoo Finance",
        "timezone": "Africa/Lagos"
    }


# ==========================================
# ROOT STATUS
# ==========================================

@app.get("/api")
def api_status():

    return {
        "message": "FOREX AI PRO V4.1 API is running",
        "status": "online",
        "execution_enabled": False
    }
